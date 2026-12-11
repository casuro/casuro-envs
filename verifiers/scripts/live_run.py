"""One live run, end to end, through verifiers' own runner (`vf-run`).

    export CASURO_API_URL=...
    export CASURO_API_KEY=...            # or --key-file <file holding the key>
    python scripts/live_run.py --episode <episode id>@<version>

It runs `vf-run casuro-verifiers -n 1 -r 1` with a person in the agent's seat
(the `casuro_person` harness in this folder) on the local `subprocess`
runtime, so no model and no Docker are needed. The task's setup starts a run
on Casuro; the harness shows the run file the agent would read (link and
goal) and waits. Play the episode in your browser, hand in, press Enter:
verifiers finalizes the run, waits for Casuro's score and saves the trace,
and this script prints the reward and every metric from it.

A run is charged to the key's organization on Casuro: the episode's
characters answer from a model, and the agent judge makes one call.
`--checks-only` skips the judge.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--episode", required=True, help="<episode id>@<version>")
    parser.add_argument("--key-file", type=Path, help="read CASURO_API_KEY from this file")
    parser.add_argument("--checks-only", action="store_true", help="score with basic checks alone, no judge")
    parser.add_argument("--output-dir", type=Path, default=Path("outputs"))
    parser.add_argument("--app-url", help="also show the link on this address of the app, e.g. a local one")
    args = parser.parse_args()

    if args.key_file:
        os.environ["CASURO_API_KEY"] = args.key_file.read_text().strip()
    if args.app_url:
        os.environ["CASURO_PERSON_APP_URL"] = args.app_url
    # verifiers finds a harness by module name.
    sys.path.insert(0, str(HERE))

    from verifiers.v1.cli.run import main as vf_run

    run_name = f"casuro-live-{os.getpid()}"
    argv = [
        "casuro-verifiers",
        "-n",
        "1",
        "-r",
        "1",
        "-o",
        str(args.output_dir),
        "--run.name",
        run_name,
        "--env.taskset.episodes",
        json.dumps([args.episode]),
        "--env.agent.harness.id",
        "casuro_person",
        "--env.agent.runtime.type",
        "subprocess",
    ]
    if args.checks_only:
        argv += ["--env.taskset.task.evaluators", json.dumps(["basic_checks"])]
    try:
        vf_run(argv)
    except SystemExit as stop:
        if stop.code not in (None, 0):
            print(f"vf-run ended with {stop.code}")

    traces = args.output_dir / run_name / "traces.jsonl"
    if not traces.exists():
        sys.exit(f"No trace was saved ({traces})")
    for line in traces.read_text().splitlines():
        for trace in json.loads(line).get("traces", []):
            casuro = trace.get("info", {}).get("casuro", {})
            print(f"\nRun       {casuro.get('run_id')} (episode {casuro.get('episode')}, version {casuro.get('version')})")
            print(f"Ended     {casuro.get('ended')}")
            print(f"Reward    {trace.get('reward')}")
            for name, value in sorted((trace.get("metrics") or {}).items()):
                print(f"  {name:32} {value}")
            for error in trace.get("errors") or []:
                print(f"Error     {error.get('stage')}: {error.get('message')}")
            print(f"\nTrace saved in {traces}")


if __name__ == "__main__":
    main()
