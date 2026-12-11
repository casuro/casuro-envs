"""One live run, end to end, from OpenEnv's own client.

Start the server first (see the README), then:

    python scripts/live_run.py --server http://127.0.0.1:8000

It starts a run, prints the link and the goal, and waits. Give the link to
any agent that can use a browser (or open it yourself), let it work until
it hands in, then press Enter: the script asks for the score and prints it.
Ctrl-C at the prompt abandons the run instead.

A run is charged to the key's organization on Casuro: the episode's
characters answer from a model, and the agent judge makes one call.
`--checks-only` skips the judge.
"""

import argparse
import json

from casuro_episodes import CasuroEpisodeEnv, EpisodeAction


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    parser.add_argument("--episode", help="needed when the server pins more than one")
    parser.add_argument("--checks-only", action="store_true", help="score with basic checks alone, no judge")
    args = parser.parse_args()

    reset_args = {}
    if args.episode:
        reset_args["episode"] = args.episode
    if args.checks_only:
        reset_args["evaluators"] = ["basic_checks"]

    with CasuroEpisodeEnv(base_url=args.server).sync() as env:
        opened = env.reset(**reset_args).observation
        print(f"Episode   {opened.episode_name} (version {opened.version})")
        print(f"Run       {opened.run_id}, {opened.minutes} minutes once opened")
        print(f"Link      {opened.url}")
        print(f"Goal\n{opened.goal}\n")
        command = "finish"
        try:
            input("Press Enter once the agent has handed in (Ctrl-C to abandon)... ")
        except KeyboardInterrupt:
            print()
            command = "abandon"
        result = env.step(EpisodeAction(command=command))
        while not result.done:
            print(f"Scoring, still waiting for {result.observation.metadata.get('pending')}")
            result = env.step(EpisodeAction(command=command))
        print(f"\nReward    {result.reward}")
        print(json.dumps(result.observation.metadata, indent=2))


if __name__ == "__main__":
    main()
