"""Harbor trials of a generated task against a fake of Casuro's API: no account, no cost.

    python scripts/fake_trial.py

It serves tests/fake_casuro.py on this machine, writes a task for its
episode (no browser in the agent's container), and runs three trials with
`harbor run` on local Docker:

    nop          Harbor's do-nothing agent: no run is started, reward 0
    hand-in      opens the run and hands it in: the fake's score, criteria and checks
    walk-away    opens the run and stops: the collect hook abandons it, and it is scored

Each must give the expected reward.json, and the sidecar's own copy in the
trial's artifacts must match it. Needs Docker with the Compose plugin. On
Linux, pass --bind 0.0.0.0 so the containers can reach the fake.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "tests"))
import generate  # noqa: E402
from fake_casuro import EPISODE, KEY, FakeCasuro  # noqa: E402

HOST = "host.docker.internal"
# Containers reach the machine running the fake by this name.
OVERLAY = f"""services:
  main:
    extra_hosts: ["{HOST}:host-gateway"]
  casuro:
    extra_hosts: ["{HOST}:host-gateway"]
"""

EXPECTED = {
    "nop": {"reward": 0.0},
    "check_agents:HandInPlayer": {
        "reward": 0.7,
        "criterion/accuracy": 0.625,
        "criterion/tone": 0.75,
        "check/deliverable:handover": 0.0,
        "check/finished": 1.0,
    },
    "check_agents:WalkAwayPlayer": {
        "reward": 0.7,
        "criterion/accuracy": 0.625,
        "criterion/tone": 0.75,
        "check/deliverable:handover": 0.0,
        "check/finished": 0.0,
    },
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bind", default="127.0.0.1", help="the address the fake listens on")
    parser.add_argument("--out", type=Path, default=Path(tempfile.mkdtemp(prefix="casuro-fake-trial-")))
    args = parser.parse_args()

    fake = FakeCasuro()
    server = fake.serve(args.bind, 0)
    api_url = f"http://{HOST}:{server.server_address[1]}"
    fake.link_base = api_url
    try:
        api = generate.CasuroApi(f"http://127.0.0.1:{server.server_address[1]}", KEY)
        episode = next(e for e in api.episodes() if e.id == EPISODE)
        api.close()
        options = generate.Options(browser="none", label="Harbor check", score_timeout_s=60)
        task = generate.generate(episode, args.out / "tasks", options, force=True)
        overlay = args.out / "fake-host.yaml"
        overlay.write_text(OVERLAY)
        env = {
            **os.environ,
            "CASURO_API_URL": api_url,
            "CASURO_API_KEY": KEY,
            "PYTHONPATH": os.pathsep.join(filter(None, [str(HERE), os.environ.get("PYTHONPATH")])),
        }
        beside = Path(sys.executable).parent / "harbor"
        harbor = str(beside) if beside.exists() else "harbor"
        failures = []
        for agent, expected in EXPECTED.items():
            job = f"check-{agent.rsplit(':', 1)[-1].lower()}"
            command = [
                harbor,
                "run",
                "--path",
                str(task),
                "--agent",
                agent,
                "--env",
                "docker",
                "--extra-docker-compose",
                str(overlay),
                "--jobs-dir",
                str(args.out / "jobs"),
                "--job-name",
                job,
                "--n-concurrent",
                "1",
                "--quiet",
                "--yes",
            ]
            subprocess.run(command, env=env, check=False)
            results = sorted((args.out / "jobs" / job).glob("*/result.json"))
            if not results:
                failures.append(f"{agent}: no trial result")
                continue
            trial = json.loads(results[0].read_text())
            rewards = (trial.get("verifier_result") or {}).get("rewards")
            copy = results[0].parent / "artifacts" / "casuro" / "reward.json"
            copied = json.loads(copy.read_text()) if copy.exists() else None
            verdict = "ok" if rewards == expected and copied == expected else "FAILED"
            print(f"{verdict:<7} {agent:<30} reward.json {rewards}  sidecar copy {copied}")
            if trial.get("exception_info"):
                error = trial["exception_info"]
                print(f"        {error.get('exception_type')}: {error.get('exception_message')}")
            if verdict != "ok":
                failures.append(agent)
        open_runs = [run.id for run in fake.runs.values() if run.state in ("issued", "running")]
        if open_runs:
            failures.append(f"runs left open: {open_runs}")
        if fake.seen_keys != {KEY}:
            failures.append("the fake saw a request without the key")
        print(f"\nRuns started: {len(fake.runs)}, left open: {len(open_runs)}. Output in {args.out}")
        for failure in failures:
            print(f"FAILED  {failure}")
        return 1 if failures else 0
    finally:
        server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
