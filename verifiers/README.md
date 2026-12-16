# Casuro episodes for verifiers

A [verifiers](https://github.com/PrimeIntellect-ai/verifiers) environment
for Casuro episodes, built against `verifiers` 0.5.1 (the v1 API,
`import verifiers.v1 as vf`). One task per episode, each at one version.

One rollout:

1. **Setup**, on your machine: starts a run on Casuro and writes its link
   and goal to `casuro/run.md` in the agent's working directory. Your API
   key stays on your machine; the agent never sees it.
2. **The agent** opens the link in a browser and works the episode until it
   hands in. By default that is verifiers' `browser-use` harness.
3. **Finalize**, on your machine: gives a running episode a few seconds to
   record its hand-in, then ends the run where it stands if it was not
   handed in.
4. **Scoring** waits for Casuro's score (the agent judge reads the whole
   run, about a minute) and records:

| | Name | Value |
|---|---|---|
| Reward | `casuro` | The run's score, 0 to 1. The only reward |
| Metric | `criterion/<id>` | Each rubric criterion, 0 to 1 |
| Metric | `check/<id>` | Each basic check: 1 passed, 0 not |
| Metric | `evaluator/<kind>` | Each evaluator's own score |

`trace.info["casuro"]` holds the run id, the episode version the run took,
why it ended (`handed_in`, `abandoned`, `time`, `budget`, `never_opened`, or
`revoked` when someone in your organization withdrew the run in Casuro),
and each evaluator's result with its version, the judge's model and its
quotes from the run as evidence.

## Install

Python 3.11 to 3.14. Install it straight from git into the environment you
run verifiers from (it brings `verifiers` 0.5.1):

```bash
pip install "git+https://github.com/casuro/casuro-envs#subdirectory=verifiers"
# or: uv pip install "git+https://github.com/casuro/casuro-envs#subdirectory=verifiers"
```

To work on the adapter itself, clone the repository and run `uv sync` in
this folder, then prefix the commands below with `uv run`.

You need, in the shell that runs `vf-run`:

- **Casuro's key**: `export CASURO_API_KEY=...` (Settings > API keys in
  Casuro). It stays in that process; the agent never sees it.
- **The model's key.** `vf-run` calls the model through Prime Inference by
  default, with `PRIME_API_KEY` (or the Prime CLI's login). For any other
  OpenAI-compatible endpoint, name it and the variable holding its key:
  `--client.base_url https://api.openai.com/v1 --client.api_key_var OPENAI_API_KEY`.
- **Docker**, running: the default agent works in a local Docker container
  (see below).

The environment talks to Casuro's environment API at
`https://app.casuro.ai/api/env/v1`. Set `CASURO_API_URL` to use another
address: the full address, or an origin (`/api/env/v1` is added).

Find your episodes, their ids and their current versions:

```bash
curl -s -H "Authorization: Bearer $CASURO_API_KEY" https://app.casuro.ai/api/env/v1/episodes
```

## Run

```bash
vf-run casuro-verifiers -m <model> -n 1 -r 1 \
  --env.taskset.episodes '["<episode id>"]'
```

It prints `1/1 episodes ok, mean reward 0.800: outputs/<run>` and writes
every rollout to `outputs/<run>/traces.jsonl` (`-o` changes `outputs`).
The run folder is `<env>--<model>--<harness>--<short id>`.

- **One version per task.** Each episode is `<id>`, or `<id>@<version>` to
  pin one. Without a version, the task takes the episode's current version (the launched build, or the one your licence
  pins) when it is loaded, and every rollout runs at that one; each trace
  names it. With one, loading refuses an episode that has moved on. Either
  way, when the episode's owner launches a new version during a run, its
  next rollouts are refused rather than mixed in: load again to take it.
- **Ids, not slugs, for now.** Casuro's API does not list an episode's
  public slug yet and starts runs by id only, so name each episode by the
  `id` that `GET /episodes` shows. A slug pin is refused at load with the
  ids the key can run. Once the API lists slugs, loading looks a slug up
  and the task keeps the episode's id, so renaming the episode does not
  break it.
- **Five runs at once.** A Casuro key may hold 5 runs open, and `vf-run`
  plays up to 128 episodes at once by default (`-c`). So the environment
  plays at most 5 at a time in each process; the others wait before their
  agent and container start. `--env.max_open_runs <n>` lowers that, for
  example when several processes share one key (their total must stay at 5
  or below).
- **The agent.** The defaults are the `browser-use` harness on local Docker,
  in Microsoft's Playwright image (it carries Chromium), pinned by digest.
  Override them with `--env.agent.harness.id` and `--env.agent.runtime.*`.
  Any harness whose agent can use a browser will do: the prompt tells it to
  read `casuro/run.md` and open the link.
- **Fewer evaluators.** `--env.taskset.task.evaluators '["basic_checks"]'`
  skips the agent judge and its cost.

Every rollout's run is ended, never left open: by finalize; by the
environment when the agent failed (verifiers then skips finalize); by the
next attempt when verifiers retries; and, as a last resort, when the
process exits. A run whose link was never opened ends unscored and its
reward is 0. One the agent opened is scored on what it did.

Casuro's run page will not open a run whose organization is out of
credits, and the API cannot say so: such a run looks like one the agent
never opened. Finalize logs a warning naming both causes; check the
organization's credits in Casuro (Settings > Billing) when every reward is 0.

If Casuro cannot score a run (every scorer failed, or no score within
`score_timeout_s`), scoring raises instead of recording 0, so the failure
is not counted against the agent.

### Settings

`--env.taskset.task.<name>`:

| Name | Default | Meaning |
|---|---|---|
| `label` | `verifiers` | Each run's name on Casuro; the trace id is appended |
| `evaluators` | all of the episode's | Score with fewer evaluators |
| `handin_grace_s` | 10 | How long finalize lets a running episode record a hand-in |
| `score_timeout_s` | 900 | How long scoring waits for the score |
| `poll_s` | 3 | How often it asks |
| `agent_grace_s` | 300 | How long past the episode's minutes the agent may go on before verifiers stops it; finalize and scoring still run. `--env.agent.timeout.rollout` overrides it |

## Check it

verifiers' own validator, without an agent:

```bash
vf-validate casuro-verifiers --runtime.type subprocess \
  --taskset.episodes '["<episode id>"]'
```

Pass `--runtime.type subprocess`, because the validator's default runtime
is Prime's sandboxes, which are billed. Each check starts a real run on
Casuro. A run that is never opened is not scored and costs no judge call.

Observed with `verifiers` 0.5.1, against a fake of Casuro's API: the command
exits 0, the `noop` check is `valid` (an unopened run scores 0), and the
`gold` check is `unchecked`. It has not yet been run against Casuro itself.

### Play it yourself

`scripts/live_run.py` runs one rollout through `vf-run` with you in the
agent's seat (no model, no Docker): it shows the run file the agent would
read, waits while you play the episode in your browser and hand in, then
prints the reward and every metric.

```bash
python scripts/live_run.py --episode <episode id>[@<version>]
```

`--checks-only` skips the judge. The run is charged to your organization
like any other.

## What is not supported

- **Deterministic replay.** The people in an episode answer from a model,
  and the judge is a model: two runs of the same agent can score
  differently.
- **An oracle run.** There is no model-free way to play an episode well,
  so `vf-validate`'s gold check is `unchecked`.
- **Prime's hosted runtime and `prime env push`.** Neither has been tried.
- **A network allowlist** for the agent's container. The hosts the run page
  needs have not been measured.

- **The work happens in a web page.** The model works the episode through
  the browser harness's tool, which shows it page text and the page's
  structure, not screenshots.
- **Not self-contained.** The episode runs on Casuro, so the machine
  running the agent needs network access to it.
- **The episode's clock is real time** from when the link is first opened.

## Tests

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
```

The 49 tests run against a fake of Casuro's API served on this machine and
make no other network calls. They include `vf-validate`, `vf-run` with a
crashing agent, and `scripts/live_run.py`, each run as you would run it.
The `browser-use` harness inside the Playwright image has not been run in
these tests, because a real check needs a model.
