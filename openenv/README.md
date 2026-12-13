# Casuro episodes for OpenEnv

An [OpenEnv](https://github.com/openenv/OpenEnv) environment server for
Casuro episodes, built against `openenv` 1.0.0. You run the server where
your API key can live; your trainer reaches it with OpenEnv's client.

One episode is one step:

1. `reset()` starts a run and returns a link and the goal.
2. Your agent opens the link in its own browser and works the episode
   until it hands in. The environment does not drive the browser.
3. `step(EpisodeAction(command="finish"))` waits for the score and
   returns `done`, the score as `reward` (0 to 1), and the score of each
   rubric criterion in `metadata["criteria"]`.

## Run the server

Python 3.10 or newer. Install it straight from git into any environment:

```bash
pip install "git+https://github.com/casuro/casuro-envs#subdirectory=openenv"
# or: uv pip install "git+https://github.com/casuro/casuro-envs#subdirectory=openenv"
export CASURO_API_KEY=...            # Settings > API keys in Casuro
export CASURO_EPISODES=<episode id or slug>
casuro-openenv-server --port 8000
```

That installs the package `casuro_episodes` (the client and the server)
and the command `casuro-openenv-server` (`--host`, default `127.0.0.1`;
`--port`, default 8000).

To work on the adapter itself, clone the repository and use
[uv](https://docs.astral.sh/uv/) from this folder (Python started one level
up would import this folder instead of the `openenv` library):

```bash
uv sync
uv run uvicorn server.app:app --host 127.0.0.1 --port 8000
```

The server talks to Casuro's environment API at
`https://app.casuro.ai/api/env/v1`. Set `CASURO_API_URL` to use another
address. It binds to this machine only, because it holds your key: put your
trainer on the same machine, or put the server behind your own access
control.

Find your episodes, their ids and their current versions with:

```bash
curl -s -H "Authorization: Bearer $CASURO_API_KEY" https://app.casuro.ai/api/env/v1/episodes
```

An episode is named by its id or by its public slug (the last part of its
address on Casuro's Hub). The server looks a slug up at the episode's first
run and keeps its id for as long as it runs, so renaming the episode does
not break the pin. Runs and observations name the episode by its id.

Pin a version with `@`: `CASURO_EPISODES=<episode>@<version>`. Without
one, the server runs the episode at its current version: the launched
build, or the one your licence pins. It looks that version up at the
episode's first run and keeps it for as long as it runs. Either way, every
run is started at that one version, so scores from two versions are never
mixed: when the episode's owner launches a new version, `reset` is refused
until you pin the new one, or restart the server if you pinned none. Pin
several episodes with a comma: `CASURO_EPISODES=ep_a@v1,refund-day`, then
`reset(episode="ep_a")`.

Do not put the server on a public Hugging Face Space: the Space would hold
your key. `server/Dockerfile` describes a container
(`docker build -t casuro-episodes -f server/Dockerfile .`): pass the
variables above at `docker run`. That image has not been built in this
repository's own checks yet.

## Use it from a trainer

```python
from casuro_episodes import CasuroEpisodeEnv, EpisodeAction

with CasuroEpisodeEnv(base_url="http://127.0.0.1:8000").sync() as env:
    opened = env.reset()
    run_my_agent(url=opened.observation.url, goal=opened.observation.goal)

    result = env.step(EpisodeAction(command="finish"))
    while not result.done:  # still being scored: ask again
        result = env.step(EpisodeAction(command="finish"))

    print(result.reward)  # the run's score, 0 to 1
    print(result.observation.metadata["criteria"])  # each criterion, 0 to 1
```

`scripts/live_run.py` does exactly this with you (or any agent) in the
middle: it prints the link, waits for Enter, and prints the score.

### Reset

| Argument | Meaning |
|---|---|
| `episode` | Which pinned episode; needed only when several are pinned |
| `label` | The run's name on Casuro (default `OpenEnv`, or `CASURO_RUN_LABEL`) |
| `evaluators` | Score with fewer evaluators, e.g. `["basic_checks"]` to skip the judge and its cost |
| `seed` | Accepted and ignored: the people in an episode answer from a model, so a run cannot be replayed |

The observation carries `url`, `goal`, `run_id`, `episode`,
`episode_name`, `version`, `minutes` (the time the agent has once it opens
the link) and `expires_at` (when an unopened link stops working).
`metadata["criteria"]` lists the rubric's criteria.

### Step

| Command | What it does |
|---|---|
| `finish` | The agent is done. Gives a running episode a few seconds to record its hand-in, ends it where it stands if it was not handed in, then waits for the score |
| `abandon` | The agent failed. Ends the run now; what it did is still scored |

One `step` waits at most 45 seconds (below the client's 60-second message
timeout), then returns `done=False` with `state="scoring"` and the
evaluators still pending in `metadata["pending"]`: call `step` again. After
15 minutes in all, the run ends with `reward=None` and
`metadata["error"]="score_timeout"`.

The last observation's `metadata`:

| Key | Meaning |
|---|---|
| `overall` | The run's score, the same as `reward` |
| `criteria` | Each criterion's score, 0 to 1 |
| `evaluators` | Each evaluator's own result: its kind and version, the judge's model, and its quotes from the run as evidence |
| `ended` | `handed_in`, or why it was ended early: `abandoned`, `time`, `budget`, `never_opened` |
| `version` | The episode version the run took |
| `error` | `scoring_failed` or `score_timeout`; `reward` is then `None` |

A link never opened ends with `reward=0.0`.

### Sessions and runs

A run lasts across calls, so the environment is reached over OpenEnv's
WebSocket (what `CasuroEpisodeEnv` uses). The stateless HTTP `/reset` and
`/step` answer 409. A session holds one run; a new `reset` or a closed
session ends a run that is still open. A Casuro key may hold 5 runs open
at once, so the server allows 5 sessions (`CASURO_MAX_SESSIONS`).

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `CASURO_API_URL` | `https://app.casuro.ai/api/env/v1` | The environment API's address: the full address, or an origin (`/api/env/v1` is added) |
| `CASURO_API_KEY` | none | Your organization's API key |
| `CASURO_EPISODES` | none | `<episode id or slug>[@<version>]`, comma separated |
| `CASURO_RUN_LABEL` | `OpenEnv` | Each run's name on Casuro |
| `CASURO_STEP_WAIT_S` | 45 | Longest wait of one `step` |
| `CASURO_SCORE_TIMEOUT_S` | 900 | Longest wait for a score in all |
| `CASURO_HANDIN_GRACE_S` | 10 | Time `finish` gives a running episode to record its hand-in |
| `CASURO_POLL_S` | 2 | Time between two looks at a run's state or score |
| `CASURO_MAX_SESSIONS` | 5 | Sessions (runs) open at once |

## What is not supported

- **Deterministic replay.** The people in an episode answer from a model,
  and the judge is a model: two runs of the same agent can score
  differently. `seed` is accepted and ignored, and the manifest declares
  the judge (`capabilities.llm_judged`).
- **An oracle run.** No run is known to score the maximum, so OpenEnv's
  `semantic.oracle_max` check cannot pass.
- **Plain HTTP `/reset` and `/step`.** They answer 409: use the WebSocket.
- **One step per episode.** The agent works in its own browser, so a
  trainer that expects an observation (a screenshot) after every action
  sees only the start and the end.
- **Not self-contained.** The episode runs on Casuro, so the server needs
  network access to it.

## Tests and validation

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
```

The 22 tests run against a fake of Casuro's API and make no network calls.
They include a full run over OpenEnv's real server and WebSocket,
in-process.

OpenEnv's validator, run with `openenv` 1.0.0:

- **`openenv validate . --level static --skip-build`:** `static.manifest`
  passes. The other nine static checks report SKIP, "grader not implemented
  in this build". The verdict is WARN, the same verdict OpenEnv's own
  scaffold gets.
- **`openenv validate --url <the server's address> --level runtime`:** all
  six checks pass (`openapi_version_available`, `health_endpoint`,
  `metadata_endpoint`, `schema_endpoint`, `mcp_endpoint`,
  `mode_endpoint_consistency`). The verdict is PASS. This was run against
  the server started as above, with a fake of Casuro's API behind it.
- **Not run:** the Docker-based runtime and semantic levels. They would
  start real, charged runs. `runtime.seed_control` and
  `runtime.episode_determinism` cannot pass, because a run cannot be
  replayed. `semantic.oracle_max` cannot pass either, because there is no
  oracle.

`scripts/live_run.py` makes one real run from OpenEnv's client. It prints
the link and waits for you, or any agent, to hand in. It is charged like
any run.
