"""verifiers' own commands, run as a user runs them, against the fake API.

Slower than the other tests: each starts the framework in its own process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fake_casuro import EPISODE, KEY, VERSION, FakeServer

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent
PIN = json.dumps([f"{EPISODE}@{VERSION}"])


def framework_env(served: FakeServer, *paths: Path) -> dict[str, str]:
    return {
        **os.environ,
        "CASURO_API_URL": served.url,
        "CASURO_API_KEY": KEY,
        "PYTHONPATH": os.pathsep.join(str(p) for p in paths),
    }


def no_key_in(folder: Path) -> bool:
    return all(KEY not in p.read_text(errors="replace") for p in folder.rglob("*") if p.is_file())


def test_vf_validate_passes_the_noop_check_and_reports_gold_unchecked(served: FakeServer, tmp_path: Path) -> None:
    done = subprocess.run(
        [BIN / "vf-validate", "casuro-verifiers", "--taskset.episodes", PIN, "--runtime.type", "subprocess", "-o", tmp_path],
        env=framework_env(served),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    [summary] = tmp_path.rglob("summary.json")
    checks = json.loads(summary.read_text())["checks"]
    assert checks["noop"]["valid"] == 1
    assert checks["gold"]["unchecked"] == 1
    # The untouched run expired and scored 0; the gold check's run was ended at exit.
    assert served.fake.open_runs() == []
    assert no_key_in(tmp_path)


def test_vf_run_with_a_person_in_the_agent_s_seat(served: FakeServer, tmp_path: Path) -> None:
    """scripts/live_run.py, with the fake handing in while the "person" plays."""
    played = subprocess.Popen(
        [
            sys.executable,
            ROOT / "scripts" / "live_run.py",
            "--episode",
            f"{EPISODE}@{VERSION}",
            "--output-dir",
            tmp_path,
            "--app-url",
            "https://app.other.example",
        ],
        env=framework_env(served),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    output: list[str] = []
    reader = threading.Thread(target=lambda: output.extend(played.stdout))
    reader.start()
    deadline = time.monotonic() + 60
    while "run_1" not in served.fake.runs and time.monotonic() < deadline:
        time.sleep(0.1)
    served.fake.open("run_1")
    served.fake.hand_in("run_1")
    played.stdin.write("\n")
    played.stdin.close()
    played.wait(timeout=120)
    reader.join()
    shown = "".join(output)
    assert played.returncode == 0, shown
    assert "Link: https://app.example/run/tok_run_1" in shown
    assert "Open it at https://app.other.example/run/tok_run_1" in shown
    assert "Clear the refund queue" in shown
    assert "Reward    0.7" in shown
    assert "criterion/tone" in shown and "check/handed_in" in shown
    [traces] = tmp_path.rglob("traces.jsonl")
    [trace] = json.loads(traces.read_text())["traces"]
    assert trace["ok"] is True
    assert trace["info"]["casuro"]["ended"] == "handed_in"
    assert served.fake.open_runs() == []
    assert no_key_in(tmp_path)


def test_vf_run_ends_the_run_of_a_crashed_agent(served: FakeServer, tmp_path: Path) -> None:
    """verifiers skips finalize after a harness failure; the env still ends the run."""
    done = subprocess.run(
        [
            BIN / "vf-run",
            "casuro-verifiers",
            "-n",
            "1",
            "-r",
            "1",
            "-o",
            tmp_path,
            "--env.taskset.episodes",
            PIN,
            "--env.agent.harness.id",
            "crashing_harness",
            "--env.agent.runtime.type",
            "subprocess",
        ],
        env=framework_env(served, Path(__file__).parent),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 1  # vf-run reports the failed episode
    log = done.stdout + done.stderr
    assert "the agent crashed" in log
    # Every attempt's run was ended by the env, before the process exit's last resort.
    assert "left open by its rollout" in log
    assert served.fake.open_runs() == []
    assert no_key_in(tmp_path)


@pytest.mark.parametrize("command", ["vf-run", "vf-validate"])
def test_a_missing_key_is_said_plainly(served: FakeServer, tmp_path: Path, command: str) -> None:
    env = framework_env(served)
    del env["CASURO_API_KEY"]
    target = "--env.taskset.episodes" if command == "vf-run" else "--taskset.episodes"
    done = subprocess.run(
        [BIN / command, "casuro-verifiers", target, PIN, "-o", tmp_path],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode != 0
    assert "CASURO_API_KEY" in done.stdout + done.stderr


def test_a_wrong_key_is_said_plainly(served: FakeServer, tmp_path: Path) -> None:
    """As Casuro answers a key it does not know: 401, and the setting to fix is named."""
    env = {**framework_env(served), "CASURO_API_KEY": "csr_not_a_key"}
    done = subprocess.run(
        [BIN / "vf-run", "casuro-verifiers", "--env.taskset.episodes", PIN, "-o", tmp_path],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode != 0
    log = done.stdout + done.stderr
    assert "Casuro API 401" in log and "check CASURO_API_KEY" in log
    assert "csr_not_a_key" not in log
