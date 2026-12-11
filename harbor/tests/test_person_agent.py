"""The live check's stand-in agent: it reads the run from the sidecar and waits for the hand-in."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from person_agent import PersonAgent, relink  # noqa: E402


class FakeEnvironment:
    """Answers each `curl .../run` with the next state, as the sidecar would."""

    def __init__(self, states: list[str]):
        self.states = states
        self.commands: list[str] = []

    async def exec(self, command: str, **kwargs: Any) -> ExecResult:
        self.commands.append(command)
        state = self.states.pop(0)
        if state == "down":
            return ExecResult(stdout="", stderr="curl: (7) Failed to connect", return_code=7)
        run = {
            "runId": "run_1",
            "url": "https://app.example/run/tok_1?x=1",
            "episodeName": "First hour",
            "version": "hash-1",
            "minutes": 20,
            "goal": "Clear the queue",
            "state": state,
        }
        return ExecResult(stdout=json.dumps(run), stderr="", return_code=0)


def test_a_link_moves_to_another_app_address() -> None:
    assert relink("https://app.example/run/tok_1?x=1", "https://app.other.example") == "https://app.other.example/run/tok_1?x=1"
    assert relink("https://app.example/run/tok_1", None) == "https://app.example/run/tok_1"


def test_it_prints_the_link_and_waits_for_the_hand_in(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    agent = PersonAgent(logs_dir=tmp_path, app_url="https://app.other.example", poll_s=0)
    environment = FakeEnvironment(["issued", "running", "down", "running", "finished"])
    asyncio.run(agent.run("", environment, AgentContext()))  # type: ignore[arg-type]
    printed = capsys.readouterr().out
    assert "Link      https://app.other.example/run/tok_1?x=1" in printed
    assert "Goal\nClear the queue" in printed
    assert "is finished" in printed
    assert environment.states == []
    assert all(command.startswith("curl -fsS --max-time 30 http://casuro:8080/run") for command in environment.commands)
    assert json.loads((tmp_path / "run.json").read_text())["link"] == "https://app.other.example/run/tok_1?x=1"


def test_a_sidecar_that_does_not_answer_at_first_fails_the_agent(tmp_path: Path) -> None:
    agent = PersonAgent(logs_dir=tmp_path, poll_s=0)
    with pytest.raises(RuntimeError, match="did not answer"):
        asyncio.run(agent.run("", FakeEnvironment(["down"]), AgentContext()))  # type: ignore[arg-type]


def test_unknown_options_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown option 'nope'"):
        PersonAgent(logs_dir=tmp_path, nope=1)
