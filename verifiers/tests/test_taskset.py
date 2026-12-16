from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
import verifiers.v1 as vf
from verifiers.v1.trace import TraceTask

from casuro_verifiers import runs
from casuro_verifiers.api import CasuroApiError
from casuro_verifiers.taskset import (
    RUN_FILE,
    CasuroConfig,
    CasuroState,
    CasuroTask,
    CasuroTaskConfig,
    CasuroTaskset,
)
from fake_casuro import EPISODE, KEY, SLUG, VERSION, FakeCasuro

FAST = {"poll_s": 0.01, "handin_grace_s": 0.2, "score_timeout_s": 2.0}


class FakeRuntime:
    """What the task's hooks use of a runtime: files in the agent's working directory."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def write(self, path: str, data: bytes) -> None:
        self.files[path] = data

    async def read(self, path: str, max_bytes: int | None = None) -> bytes:
        return self.files[path]


def taskset(pin: str = f"{EPISODE}@{VERSION}", **task: Any) -> CasuroTaskset:
    return CasuroTaskset(CasuroConfig(episodes=[pin], task=CasuroTaskConfig(**{**FAST, **task})))


def one_task(pin: str = f"{EPISODE}@{VERSION}", **task: Any) -> CasuroTask:
    [loaded] = list(taskset(pin, **task))
    return loaded


def new_trace(task: CasuroTask) -> vf.Trace:
    return vf.Trace(
        task=TraceTask.from_task(task),
        state=CasuroState(),
        agent=vf.AgentInfo(config=vf.AgentConfig(), name="test", trainable=False),
    )


# -- load ---------------------------------------------------------------------


def test_load_makes_one_task_per_pinned_episode(fake: FakeCasuro) -> None:
    task = one_task()
    assert task.data.id == EPISODE
    assert (task.data.episode, task.data.version, task.data.minutes) == (EPISODE, VERSION, 20)
    assert task.data.goal == "Clear the refund queue\n- You run support today"
    assert RUN_FILE in task.data.prompt_text
    assert "20 minutes" in task.data.prompt_text
    # The prompt is the same for every run: the link is only in the run file.
    assert "http" not in task.data.prompt_text


def test_the_agent_is_stopped_a_grace_after_the_episode_s_minutes(fake: FakeCasuro) -> None:
    # Nothing in verifiers or the browser-use harness bounds an agent; the episode's clock does.
    assert one_task().data.timeout.agent == 20 * 60 + 300
    assert one_task(agent_grace_s=60).data.timeout.agent == 20 * 60 + 60


def test_load_refuses_another_version(fake: FakeCasuro) -> None:
    fake.launched_version = "hash-2"
    with pytest.raises(ValueError, match="runs at version hash-2, not the pinned hash-1"):
        list(taskset())


@pytest.mark.parametrize("pin", [f"ep_other@{VERSION}", "unknown-slug"])
def test_load_refuses_an_episode_neither_listed_by_id_nor_by_slug(fake: FakeCasuro, pin: str) -> None:
    with pytest.raises(ValueError, match="not launched for, or licensed to, this key's organization") as refused:
        list(taskset(pin))
    # It names what the key can run.
    assert f"It can run: {EPISODE} (Refund day)" in str(refused.value)


def test_a_slug_pin_is_refused_plainly_while_casuro_lists_no_slugs(fake: FakeCasuro) -> None:
    # Casuro's GET /episodes lists no slug and its POST /runs takes ids only (envApi.ts).
    with pytest.raises(ValueError, match="does not list public slugs yet, so name it by its id") as refused:
        list(taskset(SLUG))
    assert EPISODE in str(refused.value)
    assert not any(c[0] == "POST" for c in fake.calls)


def test_a_key_with_no_episodes_is_said_plainly(fake: FakeCasuro, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("casuro_verifiers.taskset.list_episodes", lambda settings: [])
    with pytest.raises(ValueError, match="has no launched episode and none licensed to it"):
        list(taskset())


@pytest.mark.parametrize("pins", [[], ["@hash-1"], ["ep_refunds@"]])
def test_load_needs_at_least_one_well_formed_pin(fake: FakeCasuro, pins: list[str]) -> None:
    with pytest.raises(ValueError):
        list(CasuroTaskset(CasuroConfig(episodes=pins)))


def test_an_episode_pinned_without_a_version_runs_at_the_current_one(fake: FakeCasuro) -> None:
    task = one_task(EPISODE)
    assert (task.data.episode, task.data.version) == (EPISODE, VERSION)
    # Resolved once, at load: a version launched later is refused, not mixed in.
    fake.launched_version = "hash-2"
    trace = new_trace(task)
    with pytest.raises(CasuroApiError, match="launched version is hash-2, not hash-1"):
        asyncio.run(task.setup(trace, FakeRuntime()))
    assert fake.calls[-1] == ("POST", "/runs", {"episode": EPISODE, "version": VERSION, "label": f"verifiers {trace.id[:12]}"})
    # A new load takes the new version.
    assert one_task(EPISODE).data.version == "hash-2"


@pytest.mark.parametrize("pin", [SLUG, f"{SLUG}@{VERSION}"])
def test_an_episode_pinned_by_its_public_slug_is_run_by_its_id(fake: FakeCasuro, pin: str) -> None:
    # Once the API lists slugs, a slug pin is looked up and the task keeps the id it found.
    fake.lists_slugs = True
    task = one_task(pin)
    assert (task.data.id, task.data.episode, task.data.version, task.data.name) == (EPISODE, EPISODE, VERSION, "Refund day")
    # A rename after load does not break the task: it holds the id.
    fake.slug = "refund-day-renamed"
    trace = new_trace(task)
    asyncio.run(task.setup(trace, FakeRuntime()))
    assert fake.calls[-1] == ("POST", "/runs", {"episode": EPISODE, "version": VERSION, "label": f"verifiers {trace.id[:12]}"})
    assert trace.info["casuro"]["episode"] == EPISODE


# -- setup --------------------------------------------------------------------


def test_setup_starts_a_run_of_the_pinned_version_and_writes_the_run_file(fake: FakeCasuro) -> None:
    task, runtime = one_task(), FakeRuntime()
    trace = new_trace(task)
    asyncio.run(task.setup(trace, runtime))

    [(method, path, body)] = [c for c in fake.calls if c[0] == "POST"]
    assert (method, path) == ("POST", "/runs")
    assert body["version"] == VERSION
    assert body["label"] == f"verifiers {trace.id[:12]}"
    assert "evaluators" not in body
    info = trace.info["casuro"]
    assert info == {"run_id": "run_1", "episode": EPISODE, "version": VERSION, "label": body["label"]}
    written = runtime.files[RUN_FILE].decode()
    assert "Link: https://app.example/run/tok_run_1" in written
    # The run page's own instructions for an agent sit next to it.
    assert "How the page works: https://app.example/run/tok_run_1/agent.md" in written
    assert "Clear the refund queue" in written
    assert runs.is_open("run_1")


def test_the_key_never_reaches_the_agent(fake: FakeCasuro) -> None:
    task, runtime = one_task(), FakeRuntime()
    trace = new_trace(task)
    asyncio.run(task.setup(trace, runtime))
    everything_the_agent_sees = b"".join(runtime.files.values()).decode() + task.data.model_dump_json()
    assert KEY not in everything_the_agent_sees
    assert KEY not in trace.model_dump_json()


def test_setup_asks_for_fewer_evaluators(fake: FakeCasuro) -> None:
    task = one_task(evaluators=["basic_checks"])
    asyncio.run(task.setup(new_trace(task), FakeRuntime()))
    assert fake.calls[-1][2]["evaluators"] == ["basic_checks"]


def test_the_open_run_limit_is_said_plainly(fake: FakeCasuro) -> None:
    task = one_task()

    async def start_six() -> None:
        for _ in range(6):
            await task.setup(new_trace(task), FakeRuntime())

    with pytest.raises(CasuroApiError, match="This key has 5 runs open"):
        asyncio.run(start_six())


# -- finalize and scoring -----------------------------------------------------


def play(task: CasuroTask, fake: FakeCasuro, *, opened: bool, handed_in: bool) -> vf.Trace:
    trace = new_trace(task)
    runtime = FakeRuntime()

    async def rollout() -> None:
        await task.setup(trace, runtime)
        run_id = trace.info["casuro"]["run_id"]
        if opened:
            fake.open(run_id)
        if handed_in:
            fake.hand_in(run_id)
        await task.finalize(trace, runtime)
        await task.score(trace)

    asyncio.run(rollout())
    return trace


def test_a_handed_in_run_scores_its_overall_with_criteria_as_metrics(fake: FakeCasuro) -> None:
    task = one_task()
    trace = play(task, fake, opened=True, handed_in=True)
    assert trace.reward == pytest.approx(0.7)
    assert list(trace.rewards) == ["casuro"]
    assert trace.metrics == {
        "criterion/tone": 0.75,
        "criterion/accuracy": 0.625,
        "check/handed_in": 1.0,
        "check/reply": 1.0,
        "evaluator/basic_checks": 1.0,
        "evaluator/agent_judge": 0.7,
    }
    info = trace.info["casuro"]
    assert info["ended"] == "handed_in"
    assert info["overall"] == 0.7
    judge = next(e for e in info["evaluators"] if e["evaluator"]["kind"] == "agent_judge")
    assert judge["evaluator"]["judgeModel"] == "provider/judge-model"
    assert judge["evidence"][0]["quote"] == "Thanks for waiting"
    assert ("POST", "/runs/run_1/abandon", None) not in fake.calls
    # The reward and the metrics share one read of the score.
    assert [c[1] for c in fake.calls].count("/runs/run_1/score") == 1
    assert not runs.is_open("run_1")


def test_a_run_left_running_is_ended_where_it_stands_and_scored(fake: FakeCasuro) -> None:
    trace = play(one_task(), fake, opened=True, handed_in=False)
    assert ("POST", "/runs/run_1/abandon", None) in fake.calls
    assert trace.info["casuro"]["ended"] == "abandoned"
    assert trace.metrics["check/handed_in"] == 0.0
    assert trace.reward == pytest.approx(0.7)


def test_finalize_waits_for_a_hand_in_being_recorded(fake: FakeCasuro) -> None:
    fake.hand_in_after_reads = 2
    trace = play(one_task(), fake, opened=True, handed_in=False)
    assert ("POST", "/runs/run_1/abandon", None) not in fake.calls
    assert trace.info["casuro"]["ended"] == "handed_in"


def test_a_link_never_opened_scores_zero(fake: FakeCasuro, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        trace = play(one_task(), fake, opened=False, handed_in=False)
    assert fake.runs["run_1"].state == "expired"
    assert trace.reward == 0.0
    assert trace.rewards["casuro"].score == 0.0
    assert trace.metrics == {}
    assert trace.info["casuro"]["ended"] == "never_opened"
    # Casuro refuses to open a run its organization cannot pay for, and the API cannot say so:
    # the log names that cause next to the agent's own.
    assert "Casuro run run_1 was never opened" in caplog.text
    assert "out of credits" in caplog.text


def test_a_run_withdrawn_in_casuro_says_so_and_scores_zero(fake: FakeCasuro) -> None:
    task = one_task()
    trace = new_trace(task)

    async def rollout() -> None:
        await task.setup(trace, FakeRuntime())
        fake.open("run_1")
        fake.withdraw("run_1")
        await task.finalize(trace, FakeRuntime())
        await task.score(trace)

    asyncio.run(rollout())
    assert trace.reward == 0.0
    assert trace.info["casuro"]["ended"] == "revoked"


def test_scoring_waits_while_scorers_are_pending(fake: FakeCasuro) -> None:
    fake.score_polls_until_done = 3
    trace = play(one_task(), fake, opened=True, handed_in=True)
    assert trace.reward == pytest.approx(0.7)
    assert [c[1] for c in fake.calls].count("/runs/run_1/score") == 4


def test_checks_alone_score_the_run(fake: FakeCasuro) -> None:
    trace = play(one_task(evaluators=["basic_checks"]), fake, opened=True, handed_in=True)
    assert trace.reward == 1.0
    assert "evaluator/agent_judge" not in trace.metrics


def test_a_failed_judge_fails_scoring_instead_of_scoring_zero(fake: FakeCasuro) -> None:
    fake.judge_fails = True
    with pytest.raises(vf.TaskError, match="Every scorer of run run_1 failed"):
        play(one_task(), fake, opened=True, handed_in=True)


def test_a_score_that_never_comes_fails_scoring(fake: FakeCasuro) -> None:
    fake.score_polls_until_done = 10_000
    with pytest.raises(vf.TaskError, match="not scored within"):
        play(one_task(score_timeout_s=0.1), fake, opened=True, handed_in=True)


def test_a_saved_trace_can_be_scored_again(fake: FakeCasuro) -> None:
    task = one_task()
    first = play(task, fake, opened=True, handed_in=True)
    # Read back from disk, a trace has a plain State (verifiers does not save it).
    saved = vf.Trace.model_validate_json(first.model_dump_json())
    saved.rewards, saved.metrics = {}, {}
    asyncio.run(task.score(saved))
    assert saved.reward == pytest.approx(0.7)
    assert saved.metrics == first.metrics
