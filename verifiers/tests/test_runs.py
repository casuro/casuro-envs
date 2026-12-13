"""No run is left open: not by a crashed agent, a retry, or an exiting process."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from casuro_verifiers import runs
from casuro_verifiers.env import CasuroEnv, CasuroEnvConfig
from fake_casuro import FakeCasuro
from test_taskset import FakeRuntime, new_trace, one_task


class CrashingAgent:
    """Starts the task as a rollout would, then fails before finalize."""

    def __init__(self, fake: FakeCasuro, attempts: int = 1, opened: bool = True):
        self.fake, self.attempts, self.opened = fake, attempts, opened

    async def run(self, task) -> None:
        for _ in range(self.attempts):
            trace = new_trace(task)
            await task.setup(trace, FakeRuntime())
            if self.opened:
                self.fake.open(trace.info["casuro"]["run_id"])
        raise RuntimeError("harness exited 1")


def play_env(agent: CrashingAgent) -> None:
    env = CasuroEnv.__new__(CasuroEnv)  # run() needs no other state
    env.config = CasuroEnvConfig()
    with pytest.raises(RuntimeError, match="harness exited 1"):
        asyncio.run(env.run(one_task(), SimpleNamespace(agent=agent)))


def test_a_crashed_agent_s_run_is_ended(fake: FakeCasuro) -> None:
    play_env(CrashingAgent(fake))
    assert fake.runs["run_1"].state == "finished"
    assert fake.runs["run_1"].ended_reason == "abandoned"
    assert fake.open_runs() == []
    assert not runs.is_open("run_1")


def test_a_retry_ends_the_run_of_the_attempt_before_it(fake: FakeCasuro) -> None:
    play_env(CrashingAgent(fake, attempts=3, opened=False))
    abandons = [c[1] for c in fake.calls if c[1].endswith("/abandon")]
    # Each new attempt ends the last one's run; the env ends the final one.
    assert abandons == ["/runs/run_1/abandon", "/runs/run_2/abandon", "/runs/run_3/abandon"]
    assert fake.open_runs() == []


def test_a_finished_rollout_leaves_nothing_for_the_env_to_end(fake: FakeCasuro) -> None:
    class GoodAgent:
        async def run(self, task) -> None:
            trace, runtime = new_trace(task), FakeRuntime()
            await task.setup(trace, runtime)
            fake.open("run_1")
            fake.hand_in("run_1")
            await task.finalize(trace, runtime)

    env = CasuroEnv.__new__(CasuroEnv)
    env.config = CasuroEnvConfig()
    asyncio.run(env.run(one_task(), SimpleNamespace(agent=GoodAgent())))
    assert not any(c[1].endswith("/abandon") for c in fake.calls)


def test_runs_still_open_at_exit_are_ended(fake: FakeCasuro) -> None:
    task = one_task()
    asyncio.run(task.setup(new_trace(task), FakeRuntime()))
    assert fake.open_runs() == ["run_1"]
    runs._abandon_at_exit()
    assert fake.open_runs() == []


def test_the_env_defaults_to_a_browser_agent_in_docker() -> None:
    config = CasuroEnvConfig.model_validate({})
    assert config.agent.harness.id == "browser-use"
    assert config.agent.runtime.type == "docker"
    assert config.agent.runtime.image.startswith("mcr.microsoft.com/playwright/python:")
    assert "@sha256:" in config.agent.runtime.image
    # Overrides from the command line win.
    local = CasuroEnvConfig.model_validate({"agent": {"runtime": {"type": "subprocess"}, "harness": {"id": "null"}}})
    assert (local.agent.runtime.type, local.agent.harness.id) == ("subprocess", "null")


def test_the_env_plays_at_most_five_episodes_at_once_by_default(fake: FakeCasuro) -> None:
    """vf-run's default of 128 at once would otherwise have the sixth run refused."""
    playing, most = 0, 0

    class SlowAgent:
        async def run(self, task) -> None:
            nonlocal playing, most
            trace, runtime = new_trace(task), FakeRuntime()
            await task.setup(trace, runtime)
            playing += 1
            most = max(most, playing)
            await asyncio.sleep(0.02)
            playing -= 1
            fake.open(trace.info["casuro"]["run_id"])
            fake.hand_in(trace.info["casuro"]["run_id"])
            await task.finalize(trace, runtime)

    env = CasuroEnv.__new__(CasuroEnv)
    env.config = CasuroEnvConfig()
    assert env.config.max_open_runs == 5
    task = one_task()

    async def play_many() -> None:
        await asyncio.gather(*(env.run(task, SimpleNamespace(agent=SlowAgent())) for _ in range(12)))

    asyncio.run(play_many())
    assert most == 5
    assert len(fake.runs) == 12
    assert fake.open_runs() == []
    assert not any("runs open" in str(c) for c in fake.calls)


def test_the_open_run_cap_can_be_lowered_or_lifted() -> None:
    assert CasuroEnvConfig.model_validate({"max_open_runs": 2}).max_open_runs == 2
    assert CasuroEnvConfig.model_validate({"max_open_runs": None}).max_open_runs is None
    with pytest.raises(ValueError):
        CasuroEnvConfig.model_validate({"max_open_runs": 0})
