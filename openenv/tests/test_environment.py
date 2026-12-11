"""The environment against a fake Casuro API: one run per reset, one score per finish."""

import json

import pytest

from casuro_api import CasuroApi, CasuroApiError
from fake_casuro import EPISODE, KEY, VERSION, FakeCasuro, FakeClock
from models import EpisodeAction
from server.episode_environment import CasuroEpisodeEnvironment, Config, parse_pins


def make(fake: FakeCasuro, **overrides):
    clock = FakeClock()
    config = Config(api_url="https://api.example", api_key=KEY, pins=[(EPISODE, VERSION)], **overrides)
    env = CasuroEpisodeEnvironment(
        config=config,
        api_factory=lambda c: CasuroApi(c.api_url, c.api_key, transport=fake.transport()),
        clock=clock,
        sleep=clock.sleep,
    )
    return env, clock


FINISH = EpisodeAction(command="finish")
ABANDON = EpisodeAction(command="abandon")


def test_reset_starts_a_run_of_the_pinned_version_and_hands_back_the_link_and_goal():
    fake = FakeCasuro()
    env, _ = make(fake)
    obs = env.reset(seed=3)
    assert obs.url == "https://app.example/run/tok_run_1"
    assert obs.goal == "Clear the refund queue\n- You run support today"
    assert (obs.episode, obs.version, obs.minutes, obs.state, obs.done) == (EPISODE, VERSION, 20, "issued", False)
    assert obs.metadata["version"] == VERSION
    assert [c["id"] for c in obs.metadata["criteria"]] == ["tone", "accuracy"]
    # The run was asked for at the pinned version, and the key went only to the API.
    assert fake.calls[1] == ("POST", "/runs", {"episode": EPISODE, "version": VERSION, "label": "OpenEnv"})
    assert KEY not in obs.model_dump_json()
    assert KEY not in env.state.model_dump_json()
    assert env.state.run_id == "run_1" and env.state.phase == "open"


def test_a_server_pinned_to_an_old_version_refuses_to_start_a_run():
    fake = FakeCasuro(launched_version="hash-2")
    env, _ = make(fake)
    with pytest.raises(CasuroApiError, match="launched version is hash-2, not hash-1"):
        env.reset()
    assert fake.runs == {}


def test_only_pinned_episodes_can_be_run():
    env, _ = make(FakeCasuro())
    with pytest.raises(ValueError, match="not pinned"):
        env.reset(episode="ep_other")
    assert parse_pins(" a@1, b@2 ,") == [("a", "1"), ("b", "2")]
    with pytest.raises(ValueError, match="must be <episode id>@<version>"):
        parse_pins("a")


def test_finish_waits_for_the_judge_and_returns_the_score_and_each_criterion():
    fake = FakeCasuro()
    env, _ = make(fake)
    env.reset()
    fake.open_and_hand_in("run_1")
    fake.score_polls_until_done = 3
    result = env.step(FINISH)
    assert (result.done, result.reward, result.state) == (True, 0.7, "scored")
    assert result.metadata["criteria"] == {"tone": 0.75, "accuracy": 0.625}
    assert result.metadata["ended"] == "handed_in"
    assert result.metadata["version"] == VERSION
    assert [e["evaluator"]["kind"] for e in result.metadata["evaluators"]] == ["basic_checks", "agent_judge"]
    # A handed-in run is not abandoned, and a later step returns the same result.
    assert not any(path.endswith("/abandon") for _, path, _ in fake.calls)
    assert env.step(FINISH).reward == 0.7
    assert env.state.phase == "done"


def test_finish_ends_a_run_the_agent_never_handed_in_and_scores_what_it_did():
    fake = FakeCasuro()
    env, clock = make(fake)
    env.reset()
    fake.open("run_1")
    result = env.step(FINISH)
    # It waited the grace for a hand-in, then ended the run where it stood.
    assert clock.now >= 10
    assert ("POST", "/runs/run_1/abandon", None) in fake.calls
    assert result.done and result.metadata["ended"] == "abandoned"
    assert result.reward == 0.7


def test_a_slow_score_comes_back_over_several_steps_then_gives_up_at_the_limit():
    fake = FakeCasuro()
    env, _ = make(fake, step_wait_s=10, score_timeout_s=30)
    env.reset()
    fake.open_and_hand_in("run_1")
    fake.score_polls_until_done = 10_000
    first = env.step(FINISH)
    assert (first.done, first.reward, first.state) == (False, None, "scoring")
    assert first.metadata["pending"] == ["basic_checks", "agent_judge"]
    env.step(FINISH)
    last = env.step(FINISH)
    assert (last.done, last.reward, last.metadata["error"]) == (True, None, "score_timeout")


def test_a_failed_judge_ends_without_a_reward():
    fake = FakeCasuro()
    fake.judge_fails = True
    env, _ = make(fake)
    env.reset()
    fake.open_and_hand_in("run_1")
    result = env.step(FINISH)
    assert (result.done, result.reward, result.metadata["error"]) == (True, None, "scoring_failed")


def test_a_link_never_opened_ends_with_nothing_done():
    fake = FakeCasuro()
    env, _ = make(fake)
    env.reset()
    result = env.step(ABANDON)
    assert (result.done, result.reward, result.metadata["ended"]) == (True, 0.0, "never_opened")


def test_no_run_is_left_open_by_a_new_reset_or_a_closed_session():
    fake = FakeCasuro()
    env, _ = make(fake)
    env.reset()
    fake.open("run_1")
    env.reset()
    assert fake.runs["run_1"].ended_reason == "abandoned"
    env.close()
    assert fake.runs["run_2"].state == "expired"
    # A session that never started a run calls nothing when it closes.
    idle, _ = make(FakeCasuro())
    idle.close()


def test_step_before_reset_is_refused():
    env, _ = make(FakeCasuro())
    with pytest.raises(RuntimeError, match="call reset first"):
        env.step(FINISH)


def test_the_key_never_appears_in_an_error():
    env, _ = make(FakeCasuro())
    api = CasuroApi("https://api.example", "csr_wrong", transport=FakeCasuro().transport())
    with pytest.raises(CasuroApiError) as raised:
        api.episodes()
    assert "csr_wrong" not in str(raised.value) and "csr_wrong" not in repr(api)
    assert json.dumps(env.get_metadata().model_dump()).find(KEY) == -1


def test_the_api_address_defaults_to_casuro_and_takes_the_full_address_too():
    assert repr(CasuroApi("", KEY)) == "CasuroApi(https://app.casuro.ai/api/env/v1/)"
    assert repr(CasuroApi("https://api.example/api/env/v1/", KEY)) == "CasuroApi(https://api.example/api/env/v1/)"
    api = CasuroApi("https://api.example/api/env/v1", KEY, transport=FakeCasuro().transport())
    assert [e.id for e in api.episodes()] == [EPISODE]
