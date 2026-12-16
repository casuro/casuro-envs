# Casuro episodes for Harbor

[Harbor](https://github.com/harbor-framework/harbor) tasks for Casuro
episodes, built against `harbor` 0.28.0. `casuro-harbor-generate` writes
one task folder per episode, pinned to the episode's current version. Run it with
`harbor run` like any other task; its agent works the episode in a browser
inside the task's container, and the trial's `reward.json` is Casuro's
score.

## How a trial runs

The task's `environment/docker-compose.yaml` has two services:

- `main`, the agent's container: a desktop with Chromium, ready for
  Harbor's `computer-1` agent.
- `casuro`, a small sidecar. It alone holds your API key.

0. Before the sidecar reports healthy it lists the episodes once: if Casuro
   refuses the key, or the pinned episode or version is not there, it stops
   with the reason in its log, and Harbor fails the trial before the agent
   starts, so nothing is spent on a run that could never be scored.
1. The instruction tells the agent to open `http://casuro:8080/`. On the
   first visit the sidecar starts a run of the pinned episode version and
   redirects the browser to the run's page. A container starts at most one
   run.
2. The agent works the episode on that page and hands in.
3. When the agent phase ends, Harbor runs the task's collect hook in the
   sidecar (`[[verifier.collect]]`). The sidecar ends the run if it is still
   open (a running episode gets 10 seconds to record a hand-in first), then
   waits for the score. From then on it opens no run.
4. The verifier, `tests/test.sh`, asks the sidecar for the reward and writes
   `/logs/verifier/reward.json`. The sidecar also writes its own copy, with
   the run's details, to `/casuro/out`, which Harbor copies to the trial's
   `artifacts/casuro/`, out of the agent's reach.

If the trial is torn down while a run is still open, the sidecar abandons
it on its way out. A run is never left open.

## What you need

- Docker with the Compose plugin (`docker compose version`) and Python
  3.12 or newer.
- A Casuro API key for an organization with a launched episode, or one
  licensed to it (Settings > API keys in Casuro). To run an episode from
  Casuro's Hub, write to [support@casuro.ai](mailto:support@casuro.ai).
- A key for the model your agent runs on, in the same shell (see
  [Run it](#run-it)).

Install the generator straight from git, with Harbor itself:

```bash
uv tool install --with-executables-from harbor "git+https://github.com/casuro/casuro-envs#subdirectory=harbor"
# or, into the environment you run Harbor from:
pip install "git+https://github.com/casuro/casuro-envs#subdirectory=harbor"
export CASURO_API_KEY=...     # your organization's key
```

That installs `casuro-harbor-generate`, and `harbor` 0.28.0 with it,
with its `computer-1` extra (the SDKs `computer-1` drives Claude, OpenAI and
Gemini models with). To
work on the adapter itself, clone the repository and run `uv sync` in this
folder, then prefix the commands below with `uv run`.

The generator and the sidecar talk to Casuro's environment API at
`https://app.casuro.ai/api/env/v1`. Set `CASURO_API_URL` to use another
address: the full address, or an origin (`/api/env/v1` is added).

## Write a task

```bash
curl -s -H "Authorization: Bearer $CASURO_API_KEY" https://app.casuro.ai/api/env/v1/episodes   # ids and versions
casuro-harbor-generate --episode <episode id or slug> --out tasks
# tasks/first-hour-at-the-helpdesk  First hour at the helpdesk, version 3f9c...
```

It prints each task folder it wrote, with the episode's name and version.
The folder is named after the episode's name (lower case, hyphens), not
after its id: `First hour at the helpdesk` becomes
`tasks/first-hour-at-the-helpdesk`.

An episode is named by its id or, once Casuro's API lists slugs, by its
public slug (the last part of its address on Casuro's Hub). The generator
looks a slug up and writes the episode's id into the task, so renaming the
episode does not break it. Against a Casuro that lists no slugs yet, name
the episode by its id; the generator then prints the ids it can see.

The task is pinned to the episode's current version: the launched build, or
the one your licence pins. `--version <version>` makes the generator refuse
an episode that has moved on to another version. When the episode's owner
launches a new version, the sidecar is refused a run, so scores from two
versions are never mixed. Generate the task again to take the new version.

| Option | Meaning |
|---|---|
| `--episode` | The episode's id or public slug; repeat it for several tasks |
| `--version` | Refuse unless this is the episode's current version |
| `--out` | Where the task folders go (default `tasks`) |
| `--force` | Replace a task folder that exists |
| `--org` | The `org` of the task's `org/name` (default `casuro`) |
| `--browser none` | No browser in the agent's container, for an agent that brings its own |
| `--allowed-host` | Limit the agent's network to these hosts; repeatable. `casuro` is added for the sidecar |
| `--evaluators basic_checks` | Score with basic checks alone, skipping the judge and its cost |
| `--label` | Each run's name on Casuro (default `Harbor`) |
| `--score-timeout` | Seconds to wait for a score (default 900) |

Nothing in the folder holds your key. The sidecar reads `CASURO_API_KEY`
(and `CASURO_API_URL`, if set) from the shell that runs `harbor run`, and
the agent's container never sees either.

## Run it

```bash
export ANTHROPIC_API_KEY=...   # the key of your model's provider
harbor run -p tasks/<task folder> -a computer-1 -m <a computer-use model> --env docker --job-name casuro \
  --ak start_url=http://casuro:8080/ --ak max_turns=200
cat jobs/casuro/*/verifier/reward.json
```

`computer-1` has no turn limit of its own: without `max_turns` an agent that
never hands in keeps calling its model until the task's time limit (the
episode's minutes plus five).

`computer-1` calls the model itself, with the key Harbor finds in your
shell for the model's provider: `ANTHROPIC_API_KEY` for an `anthropic/...`
model, `OPENAI_API_KEY` for an OpenAI one (Harbor's own rules; `harbor run
--dry-run` shows what it found). The task declares no host variables in
`task.toml`, so `harbor run` asks nothing before the trial starts; Compose
passes `CASURO_API_KEY` to the sidecar alone.

`--ak start_url=http://casuro:8080/` makes `computer-1` start on the page
instead of finding the address in the instruction; `--ak max_turns=<n>`
caps its model calls.

Each trial's results land under `jobs/<job name>/<trial>/` (Harbor's
default `-o jobs`; the trial folder is the task's name and a short id):
`verifier/reward.json`, and `artifacts/casuro/casuro.json` with the run's
details.

Each trial is one run on Casuro, charged to your organization: the
episode's characters answer from a model, and the agent judge makes one
call. A key may have 5 runs open at once, so keep `--n-concurrent` (4 by
default) at 5 or below; a sixth trial fails with "This key has 5 runs
open".

## reward.json

A flat object of numbers, as Harbor requires:

```json
{
  "reward": 0.7,
  "criterion/<id>": 0.75,
  "check/finished": 1.0,
  "check/deliverable:<key>": 0.0
}
```

| Key | Meaning |
|---|---|
| `reward` | The run's score, 0 to 1 |
| `criterion/<id>` | Each rubric criterion's score, 0 to 1 (the mean over the evaluators that scored it) |
| `check/<id>` | Each basic check: 1 passed, 0 not. `finished` is "handed in, not stopped or cut off" |

The criteria's titles are in `task.toml` under `[metadata]`. Beside it,
`casuro.json` holds the run id, why the run ended (`handed_in`,
`abandoned`, `time`, `budget`, `never_opened`), the version the run took,
and each evaluator's own result: its kind and version, the judge's model,
and its quotes from the run as evidence.

- An agent that never opens the page, or a link never opened, scores
  `{"reward": 0.0}`.
- If every scorer fails, the score does not come within the time limit, or
  Casuro refused to start the run (for instance the key's 5 open runs),
  nothing is written and the trial ends in an error, not a 0. A moment in
  which Casuro does not answer (a timeout, a 502) is asked again until the
  score's time limit.

## Settings of the sidecar

Set in `environment/docker-compose.yaml` by the generator:

| Variable | Default | Meaning |
|---|---|---|
| `CASURO_API_KEY` | from your shell | Your organization's key |
| `CASURO_API_URL` | from your shell, else `https://app.casuro.ai/api/env/v1` | The environment API's address |
| `CASURO_EPISODE`, `CASURO_VERSION` | the pinned episode (id or slug) | The only episode and version it runs |
| `CASURO_RUN_LABEL` | `Harbor` | The run's name on Casuro |
| `CASURO_EVALUATORS` | all of the episode's | Comma separated, e.g. `basic_checks` |
| `CASURO_SCORE_TIMEOUT_S` | 900 | Longest wait for a score |
| `CASURO_HANDIN_GRACE_S` | 10 | Time a running episode gets to record its hand-in |

## What `harbor lint` says

Observed with `harbor` 0.28.0 and Docker Compose available, on a task
written by the generator with `--browser none`. One finding with Harbor's
default rules, by design:

- `shared-verifier`: the verifier runs in the agent's container. It only
  asks the sidecar for the reward, so the key stays in one place; a
  separate verifier would need the key a second time. The sidecar's own
  copy of the reward in the trial's artifacts is out of the agent's reach.

With `--select ALL`, `root-agent` is also reported: the agent runs as root,
Harbor's default and what `computer-1`'s own example does.

## What is not supported

- **Deterministic replay.** The people in an episode answer from a model,
  and the judge is a model: two trials of the same agent can score
  differently.
- **An oracle run.** There is no `solution/`, because solving an episode
  takes an agent working it. `harbor run -a oracle` has nothing to run.
- **Harbor's registry.** The tasks are not published there: there is no
  `dataset.toml`, and the sidecar image is built locally from
  `environment/sidecar/`, not pulled from a container registry.

- **Not self-contained.** The episode runs on Casuro, so the sidecar needs
  network access to Casuro's API, and the browser to the run page. Harbor's
  docs say a task whose environment is an outside service may not be the
  right fit; here the agent still runs in Harbor's container.
- **Network limits.** With `--allowed-host`, list every host the run page
  uses (the app's and its backend's); a page that cannot reach one breaks.

## Tests and checks

```bash
uv sync
uv run pytest                            # against a fake of Casuro's API, no network
uv run ruff check . && uv run mypy
uv run python scripts/fake_trial.py      # three Harbor trials on local Docker against the fake
uv run harbor lint tasks/<task folder>
```

The 62 tests pass. `scripts/fake_trial.py` passes on Docker Desktop for
macOS: all three trials give the expected reward, the sidecar's copy
matches, and no run is left open. The desktop image (`--browser desktop`,
the default) and `computer-1` have not been run yet, because that needs a
paid model.

`scripts/fake_trial.py` serves the fake on this machine and runs Harbor's
`nop` agent (no run, reward 0) and two scripted players: one that opens the
run and hands it in, one that opens it and walks away (the collect hook
ends it). Each trial's `reward.json` and the sidecar's copy must match the
fake's score, and no run may be left open. It costs nothing.

`scripts/live_run.py` runs one real trial with a person in place of the
agent: it writes the task without a browser, starts `harbor run` with
`scripts/person_agent.py`, prints the run's link and goal, waits until you
have played the episode and handed in, then prints the reward and each
criterion's score.

```bash
uv run python scripts/live_run.py --episode <id or slug> [--version <version>] --key-file <file holding the key>
```
