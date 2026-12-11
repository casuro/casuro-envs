"""One live trial, end to end, through Harbor's own `harbor run`.

    export CASURO_API_URL=...                     # or pass --api-url
    python scripts/live_run.py --episode <id> --version <version> --key-file <file holding the key>

It writes the episode's task folder (without a browser in the agent's
container, since a person plays it on their own machine), then starts
`harbor run` on local Docker with scripts/person_agent.py as the agent. That
agent prints the run's link and goal and waits: open the link, play the
episode and hand it in. Harbor then ends the agent phase, the sidecar waits
for the score, and the verifier writes reward.json. This script prints the
reward and each criterion's score from the trial's result.

A run is charged to the key's organization on Casuro: the episode's
characters answer from a model, and the agent judge makes one call.
`--checks-only` skips the judge.

Needs Docker with the Compose plugin (`docker compose version`).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import generate  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--episode", required=True)
    parser.add_argument("--version", required=True, help="the version to pin; refused if it is not the launched one")
    parser.add_argument("--api-url", default=os.environ.get("CASURO_API_URL", ""))
    parser.add_argument("--key-file", type=Path, help="a file holding the API key (default: CASURO_API_KEY)")
    parser.add_argument("--app-url", help="print the run link on this app address, e.g. http://localhost:3000")
    parser.add_argument("--checks-only", action="store_true", help="score with basic checks alone, no judge")
    parser.add_argument("--out", type=Path, default=Path("live"), help="where the task folder and Harbor's job go")
    args = parser.parse_args()

    key = args.key_file.read_text().strip() if args.key_file else os.environ.get("CASURO_API_KEY", "").strip()
    if not args.api_url or not key:
        print("Set the API address (--api-url or CASURO_API_URL) and the key (--key-file or CASURO_API_KEY).", file=sys.stderr)
        return 1
    env = {**os.environ, "CASURO_API_URL": args.api_url, "CASURO_API_KEY": key}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(HERE), env.get("PYTHONPATH")]))

    api = generate.CasuroApi(args.api_url, key)
    try:
        listed = {e.id: e for e in api.episodes()}
    finally:
        api.close()
    episode = listed.get(args.episode)
    if episode is None:
        print(f"Episode {args.episode} is not launched for this key's organization", file=sys.stderr)
        return 1
    if episode.version != args.version:
        print(f"Episode {args.episode} is launched at version {episode.version}, not {args.version}", file=sys.stderr)
        return 1
    options = generate.Options(browser="none", label="Harbor live", evaluators=["basic_checks"] if args.checks_only else None)
    task = generate.generate(episode, args.out / "tasks", options, force=True)

    job_name = f"casuro-live-{time.strftime('%Y%m%d-%H%M%S')}"
    jobs = args.out / "jobs"
    beside = Path(sys.executable).parent / "harbor"
    command = [
        str(beside) if beside.exists() else "harbor",
        "run",
        "--path",
        str(task),
        "--agent",
        "person_agent:PersonAgent",
        "--env",
        "docker",
        "--jobs-dir",
        str(jobs),
        "--job-name",
        job_name,
        "--n-concurrent",
        "1",
        "--yes",
    ]
    if args.app_url:
        command += ["--ak", f"app_url={args.app_url}"]
    print(f"Task      {task}\nHarbor    {' '.join(command)}\n", flush=True)
    finished = subprocess.run(command, env=env)

    results = sorted((jobs / job_name).glob("*/result.json"))
    if not results:
        print(f"No trial result in {jobs / job_name} (harbor exited {finished.returncode})", file=sys.stderr)
        return 1
    trial = json.loads(results[0].read_text())
    rewards = (trial.get("verifier_result") or {}).get("rewards")
    if trial.get("exception_info"):
        error = trial["exception_info"]
        print(f"\nTrial error: {error.get('exception_type')}: {error.get('exception_message')}")
    if not rewards:
        print(f"No reward. Trial folder: {results[0].parent}", file=sys.stderr)
        return 1
    print(f"\nReward    {rewards['reward']}")
    for name, value in rewards.items():
        if name != "reward":
            print(f"  {name:<40} {value}")
    details = results[0].parent / "artifacts" / "casuro" / "casuro.json"
    print(f"\nTrial     {results[0].parent}")
    if details.exists():
        print(f"Details   {details}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
