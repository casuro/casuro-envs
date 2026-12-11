# Casuro episodes for agent evaluation and training

[Casuro](https://casuro.ai) episodes are realistic office-work situations.
An agent opens a link and works in the apps of a simulated workplace (chat,
mail, documents, calls) alongside the people in it, then hands in its work.
Casuro scores every run two ways. Basic checks ask whether the work was
handed in and whether each deliverable has something in it. An agent judge
reads the whole run and scores each criterion of the episode's rubric,
quoting the run as evidence. The score is a number from 0 to 1.

This repository makes those episodes usable from the frameworks that labs
and agent teams already use. Each adapter lives in its own folder:

| Folder | Framework | Built against |
|---|---|---|
| [`openenv/`](openenv/) | [OpenEnv](https://github.com/openenv/OpenEnv) | `openenv` 1.0.0 |
| [`verifiers/`](verifiers/) | [verifiers](https://github.com/PrimeIntellect-ai/verifiers) (Prime Intellect) | `verifiers` 0.5.1 |
| [`harbor/`](harbor/) | [Harbor](https://github.com/harbor-framework/harbor) | `harbor` 0.28.0 |

All three follow the same rules:

1. **Your key stays with you.** Your Casuro API key stays on the machine
   that runs the adapter. It is never sent to your agent or your trainer.
2. **The adapter waits for the score.** A score takes a moment to arrive,
   because the judge reads the whole run. The adapter waits for it, up to a
   time limit.
3. **Versions are pinned.** Each adapter runs an episode only at the version
   you pin, and every result names the version that produced it.
4. **No run is left open.** A run whose agent failed is ended.

## What you need

- **A Casuro organization** with at least one launched episode.
- **An API key** for that organization. In [Casuro](https://app.casuro.ai),
  go to Settings > API keys. Runs are charged to your organization in Casuro
  credits.
- **[uv](https://docs.astral.sh/uv/)** and Python 3.12. Each adapter folder
  is its own uv project with a lockfile.

The environment API is at `https://app.casuro.ai/api/env/v1` (available from
Casuro 0.87). Every adapter uses that address by default. To use another one, set `CASURO_API_URL`,
either to an origin (`https://example.com`) or to the full API address.

List your episodes with their ids and current versions:

```bash
export CASURO_API_KEY=...   # Settings > API keys
curl -s -H "Authorization: Bearer $CASURO_API_KEY" https://app.casuro.ai/api/env/v1/episodes
```

## Quick start

Run each adapter from inside its own folder. One reason: Python started
from the repository root would import the `openenv/` folder instead of the
`openenv` library.

### OpenEnv

Run the server on the machine where your key can live. Your trainer then
reaches it with OpenEnv's client.

```bash
cd openenv
uv sync
export CASURO_API_KEY=...
export CASURO_EPISODES=<episode id>@<version>
uv run uvicorn server.app:app --host 127.0.0.1 --port 8000
```

`reset()` starts a run and returns its link and goal. Your agent works the
episode in its own browser. `step(EpisodeAction(command="finish"))` then
returns the score as `reward`. See [`openenv/README.md`](openenv/README.md).

### verifiers

```bash
cd verifiers
uv sync
export CASURO_API_KEY=...
uv run vf-run casuro-verifiers -m <model> -n 1 -r 1 -c 5 \
  --env.taskset.episodes '["<episode id>@<version>"]'
```

The default agent is verifiers' `browser-use` harness on local Docker. The
reward is `casuro`, and each rubric criterion is a metric. See
[`verifiers/README.md`](verifiers/README.md).

### Harbor

Needs Docker with the Compose plugin.

```bash
cd harbor
uv sync
export CASURO_API_KEY=...
uv run python generate.py --episode <episode id> --version <version> --out tasks
uv run harbor run -p tasks/<episode> -a computer-1 -m <a computer-use model> --env docker
```

Each trial is one run on Casuro, and `reward.json` holds Casuro's score.
See [`harbor/README.md`](harbor/README.md).

## What none of the adapters supports

- **Deterministic replay.** The people in an episode answer from a model,
  and the judge is a model, so two runs of the same agent can score
  differently. A seed is accepted where a framework asks for one, but it
  has no effect.
- **An oracle run.** No reference solution plays an episode without an
  agent. Checks that need one (OpenEnv's `semantic.oracle_max`, verifiers'
  gold check, Harbor's `oracle` agent) report that they could not run.
- **Offline use.** The episode runs on Casuro, so the machine running the
  adapter needs network access to it.

## Development

Each adapter's tests run against a fake of Casuro's API. They need no key
and make no calls to Casuro.

```bash
cd openenv   && uv sync --extra dev && uv run pytest && uv run ruff check .
cd verifiers && uv sync --extra dev && uv run pytest && uv run ruff check .
cd harbor    && uv sync && uv run pytest && uv run ruff check . && uv run mypy
```

[`.github/workflows/tests.yml`](.github/workflows/tests.yml) runs the same
commands on every push.

## Licence

[Apache-2.0](LICENSE).
