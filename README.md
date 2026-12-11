# Casuro episodes for agent evaluation and training

[Casuro](https://casuro.ai) episodes are realistic office-work situations:
an agent opens a link, works in the apps of a simulated workplace (chat,
mail, documents, calls) alongside the people in it, and hands in its work.
Casuro scores each run: basic checks (was it handed in, and each
deliverable with something in it) and an agent judge that scores every
criterion of the episode's rubric with a quote from the run.

This repository makes those episodes usable from the frameworks labs and
agent teams already use. One folder per format:

| Folder | Format | State |
|---|---|---|
| [`openenv/`](openenv/) | [OpenEnv](https://github.com/openenv/OpenEnv) | First version |
| [`verifiers/`](verifiers/) | [verifiers](https://github.com/PrimeIntellect-ai/verifiers) (Prime Intellect) | First version |
| [`harbor/`](harbor/) | [Harbor](https://github.com/harbor-framework/harbor) | First version |

All of them follow the same rules:

1. Your Casuro API key stays on the machine that runs the adapter. It is
   never sent to your agent or your trainer.
2. A score takes a moment to arrive (the judge reads the whole run). The
   adapter waits for it, up to a time limit.
3. Each adapter is pinned to an episode's version, and every result names
   the version that produced it.
4. A run whose agent failed is ended, never left open.

## What you need

- A Casuro organization with at least one launched episode.
- An API key for it: Settings > API keys in Casuro.
- The address of Casuro's environment API, given with your key.

Runs are charged to your organization in Casuro credits.
