"""The sidecar's run, from the first visit to the reward, against a fake of Casuro's API."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from casuro_api import CasuroApi, CasuroApiError
from fake_casuro import EPISODE, KEY, SLUG, VERSION, FakeCasuro, FakeClock
from sidecar import Config, Refused, ScoringFailed, Sidecar, preflight


def make(fake: FakeCasuro, tmp_path: Path, **config: object) -> tuple[Sidecar, FakeClock]:
    clock = FakeClock()
    base: dict[str, object] = {
        "api_url": "https://casuro.example",
        "api_key": KEY,
        "episode": EPISODE,
        "version": VERSION,
        "out_dir": tmp_path / "out",
    }
    settings = Config(**{**base, **config})  # type: ignore[arg-type]
    api = CasuroApi(settings.api_url, settings.api_key, transport=fake.transport())
    return Sidecar(settings, api, clock=clock, sleep=clock.sleep), clock


def finish(sidecar: Sidecar) -> tuple[dict[str, float], dict[str, object]]:
    sidecar.close()
    return sidecar.wait(5)


def written(tmp_path: Path) -> dict[str, object]:
    return {p.name: json.loads(p.read_text()) for p in (tmp_path / "out").glob("*.json")}


def test_the_first_visit_starts_one_run_at_the_pinned_version(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path, label="Harbor nightly", evaluators=["basic_checks"])
    first = sidecar.ensure_run()
    again = sidecar.ensure_run()
    assert first == again
    starts = [body for method, path, body in fake.calls if (method, path) == ("POST", "/runs")]
    assert starts == [{"episode": EPISODE, "version": VERSION, "label": "Harbor nightly", "evaluators": ["basic_checks"]}]
    described = sidecar.describe()
    assert described["url"] == first["url"]
    assert described["goal"] == "Clear the morning queue\n- It is your first day\n- Dana wants a handover by 10:30"
    assert described["minutes"] == 20
    assert described["state"] == "issued"


def test_a_new_version_is_refused_rather_than_run(tmp_path: Path) -> None:
    sidecar, _ = make(FakeCasuro(launched_version="hash-2"), tmp_path)
    with pytest.raises(CasuroApiError) as raised:
        sidecar.ensure_run()
    assert raised.value.status == 400
    assert "hash-2" in raised.value.message


def test_an_episode_not_launched_for_the_key_is_refused(tmp_path: Path) -> None:
    sidecar, _ = make(FakeCasuro(), tmp_path, episode="ep_other")
    with pytest.raises(Refused, match="not launched"):
        sidecar.ensure_run()


def test_an_episode_pinned_by_its_public_slug_is_run_by_its_id(tmp_path: Path) -> None:
    # Production's API takes ids only until its slug release, so the run is started by the listed id.
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path, episode=SLUG)
    sidecar.ensure_run()
    [(_, _, body)] = [call for call in fake.calls if call[:2] == ("POST", "/runs")]
    assert (body["episode"], body["version"]) == (EPISODE, VERSION)
    assert sidecar.describe()["episodeName"] == "First hour at the helpdesk"


def test_the_open_run_limit_is_said_as_it_is(tmp_path: Path) -> None:
    fake = FakeCasuro()
    fake.open_limit = 0
    sidecar, _ = make(fake, tmp_path)
    with pytest.raises(CasuroApiError, match="runs open"):
        sidecar.ensure_run()


def test_a_handed_in_run_gives_its_score_criteria_and_checks(tmp_path: Path) -> None:
    fake = FakeCasuro()
    fake.score_polls_until_done = 3
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    fake.hand_in(run_id)
    reward, details = finish(sidecar)
    assert reward == {
        "reward": 0.7,
        "criterion/accuracy": 0.625,
        "criterion/tone": 0.75,
        "check/deliverable:handover": 0.0,
        "check/finished": 1.0,
    }
    assert details["ended"] == "handed_in"
    assert details["runId"] == run_id
    assert details["version"] == VERSION
    assert details["pinnedVersion"] == VERSION
    evaluators = details["evaluators"]
    assert isinstance(evaluators, list)
    assert [e["evaluator"]["kind"] for e in evaluators] == ["basic_checks", "agent_judge"]
    assert not any(path.endswith("/abandon") for _, path, _ in fake.calls)
    assert written(tmp_path) == {"reward.json": reward, "casuro.json": details}


def test_a_run_still_going_when_the_agent_stops_is_ended_and_scored(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, clock = make(fake, tmp_path, handin_grace_s=10.0, poll_s=2.0)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    reward, details = finish(sidecar)
    assert ("POST", f"/runs/{run_id}/abandon", None) in fake.calls
    assert details["ended"] == "abandoned"
    assert reward["check/finished"] == 0.0
    assert reward["reward"] == 0.7
    assert clock.now >= 10.0


def test_a_hand_in_during_the_grace_is_not_abandoned(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    polls = 0
    handle = fake.handle

    def hand_in_on_second_look(method: str, path: str, auth: str, body: object) -> tuple[int, dict[str, object]]:
        nonlocal polls
        if (method, path) == ("GET", f"/api/env/v1/runs/{run_id}"):
            polls += 1
            if polls == 2:
                fake.hand_in(run_id)
        return handle(method, path, auth, body)

    fake.handle = hand_in_on_second_look  # type: ignore[method-assign]
    _, details = finish(sidecar)
    assert details["ended"] == "handed_in"
    assert not any(path.endswith("/abandon") for _, path, _ in fake.calls)


def test_a_link_never_opened_is_closed_and_scores_zero(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    reward, details = finish(sidecar)
    assert ("POST", f"/runs/{run_id}/abandon", None) in fake.calls
    assert reward == {"reward": 0.0}
    assert details["ended"] == "never_opened"


def test_an_agent_that_never_visits_scores_zero_without_a_run(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    reward, details = finish(sidecar)
    assert reward == {"reward": 0.0}
    assert details["runId"] is None
    assert fake.calls == []


def test_every_scorer_failing_is_an_error_not_a_zero(tmp_path: Path) -> None:
    fake = FakeCasuro()
    fake.judge_fails = True
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    fake.hand_in(run_id)
    sidecar.close()
    with pytest.raises(ScoringFailed, match="model refused"):
        sidecar.wait(5)
    assert set(written(tmp_path)) == {"error.json"}


def test_a_score_that_never_comes_ends_in_an_error(tmp_path: Path) -> None:
    fake = FakeCasuro()
    fake.never_scores = True
    sidecar, clock = make(fake, tmp_path, score_timeout_s=60.0)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    fake.hand_in(run_id)
    sidecar.close()
    with pytest.raises(ScoringFailed, match="not scored within 60 s"):
        sidecar.wait(5)
    assert clock.now >= 60.0


def test_the_reward_is_refused_before_the_agent_phase_is_over(tmp_path: Path) -> None:
    sidecar, _ = make(FakeCasuro(), tmp_path)
    sidecar.ensure_run()
    with pytest.raises(Refused):
        sidecar.wait(1)


def test_no_run_is_opened_once_the_agent_phase_is_over(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    finish(sidecar)
    with pytest.raises(Refused):
        sidecar.ensure_run()
    assert not any(path == "/runs" for _, path, _ in fake.calls)


def test_closing_twice_ends_the_run_once(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    sidecar.close()
    sidecar.close()
    sidecar.wait(5)
    assert [path for _, path, _ in fake.calls].count(f"/runs/{run_id}/abandon") == 1


def test_stopping_the_container_abandons_a_run_still_open(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    sidecar.shutdown()
    assert fake.runs[run_id].state == "finished"
    assert fake.runs[run_id].ended_reason == "abandoned"


def test_stopping_after_the_score_changes_nothing(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.hand_in(run_id)
    finish(sidecar)
    calls = len(fake.calls)
    sidecar.shutdown()
    assert len(fake.calls) == calls


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "CASURO_API_URL": "https://casuro.example",
        "CASURO_API_KEY": KEY,
        "CASURO_EPISODE": EPISODE,
        "CASURO_VERSION": VERSION,
        "CASURO_EVALUATORS": "basic_checks, agent_judge",
        "CASURO_SCORE_TIMEOUT_S": "120",
    }.items():
        monkeypatch.setenv(name, value)
    config = Config.from_env()
    config.check()
    assert config.evaluators == ["basic_checks", "agent_judge"]
    assert config.score_timeout_s == 120.0
    assert config.label == "Harbor"
    monkeypatch.setenv("CASURO_API_KEY", "")
    monkeypatch.setenv("CASURO_EVALUATORS", "")
    with pytest.raises(ValueError, match="CASURO_API_KEY"):
        Config.from_env().check()
    assert Config.from_env().evaluators is None


def test_the_api_address_defaults_to_casuro(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"CASURO_API_KEY": KEY, "CASURO_EPISODE": EPISODE, "CASURO_VERSION": VERSION}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("CASURO_API_URL", raising=False)
    config = Config.from_env()
    config.check()
    assert repr(CasuroApi(config.api_url, config.api_key)) == "CasuroApi(https://app.casuro.ai/api/env/v1/)"


def test_a_run_casuro_refused_to_start_is_an_error_not_a_zero(tmp_path: Path) -> None:
    # e.g. the key's 5 open runs: the agent was never given a run, so a 0 would be a lie.
    fake = FakeCasuro()
    fake.open_limit = 0
    sidecar, _ = make(fake, tmp_path)
    with pytest.raises(CasuroApiError):
        sidecar.ensure_run()
    sidecar.close()
    with pytest.raises(ScoringFailed, match="refused to start the run: .*runs open"):
        sidecar.wait(5)
    assert set(written(tmp_path)) == {"error.json"}


def test_a_start_refused_once_then_granted_is_scored(tmp_path: Path) -> None:
    fake = FakeCasuro()
    fake.open_limit = 0
    sidecar, _ = make(fake, tmp_path)
    with pytest.raises(CasuroApiError):
        sidecar.ensure_run()
    fake.open_limit = 5
    run_id = sidecar.ensure_run()["runId"]
    fake.hand_in(run_id)
    reward, _ = finish(sidecar)
    assert reward["reward"] == 0.7


def test_casuro_not_answering_for_a_moment_does_not_lose_the_score(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    run_id = sidecar.ensure_run()["runId"]
    fake.open(run_id)
    fake.hand_in(run_id)
    fake.flaky_run_calls = 3
    reward, details = finish(sidecar)
    assert reward["reward"] == 0.7
    assert details["ended"] == "handed_in"


def test_casuro_not_answering_past_the_deadline_is_an_error(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, clock = make(fake, tmp_path, score_timeout_s=30.0, handin_grace_s=0.0)
    run_id = sidecar.ensure_run()["runId"]
    fake.hand_in(run_id)
    fake.flaky_run_calls = 10_000
    sidecar.close()
    with pytest.raises(ScoringFailed, match="502"):
        sidecar.wait(5)
    assert 30.0 <= clock.now < 40.0


def test_a_refusal_that_is_not_transient_is_not_asked_again(tmp_path: Path) -> None:
    fake = FakeCasuro()
    sidecar, _ = make(fake, tmp_path)
    sidecar._run = {"runId": "run_gone", "url": "https://app.example/run/x"}
    sidecar.close()
    with pytest.raises(ScoringFailed, match="404"):
        sidecar.wait(5)
    assert [path for _, path, _ in fake.calls] == ["/runs/run_gone"]


def test_preflight_accepts_the_pinned_episode_and_version() -> None:
    config = Config(api_url="https://casuro.example", api_key=KEY, episode=EPISODE, version=VERSION)
    api = CasuroApi(config.api_url, config.api_key, transport=FakeCasuro().transport())
    assert preflight(config, api).id == EPISODE


@pytest.mark.parametrize(
    ("change", "fake", "message"),
    [
        ({"api_key": "csr_wrong"}, FakeCasuro(), "refused CASURO_API_KEY at https://casuro.example/api/env/v1: A valid API key"),
        ({"episode": "ep_other"}, FakeCasuro(), "ep_other is not launched"),
        ({}, FakeCasuro(launched_version="hash-2"), "now runs at version hash-2, not the pinned hash-1"),
    ],
)
def test_preflight_stops_a_trial_that_could_never_run(change: dict[str, Any], fake: FakeCasuro, message: str) -> None:
    # The sidecar never turns healthy, so Harbor fails the trial before the agent spends anything.
    base = Config(api_url="https://casuro.example", api_key=KEY, episode=EPISODE, version=VERSION)
    config = dataclasses.replace(base, **change)
    api = CasuroApi(config.api_url, config.api_key, transport=fake.transport())
    with pytest.raises(ValueError, match=message):
        preflight(config, api)
