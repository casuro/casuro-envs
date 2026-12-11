# Casuro episodes for verifiers

A [verifiers](https://github.com/PrimeIntellect-ai/verifiers) environment
for Casuro episodes, built against `verifiers` 0.5.1 (the v1 API,
`import verifiers.v1 as vf`). One task per episode, at a version you pin.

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
why it ended (`handed_in`, `abandoned`, `time`, `budget`, `never_opened`),
and each evaluator's result with its version, the judge's model and its
quotes from the run as evidence.

## Install

Python 3.11 to 3.14. From this folder:

```bash
uv pip install -e .
export CASURO_API_URL=...     # the environment API's address, given with your key
export CASURO_API_KEY=...     # Settings > API keys in Casuro
```

Find an episode's id and current version:

```bash
curl -s -H "Authorization: Bearer $CASURO_API_KEY" "$CASURO_API_URL/api/env/v1/episodes"
```

## Run

```bash
vf-run casuro-verifiers -m <model> -n 1 -r 1 -c 5 \
  --env.taskset.episodes '["<episode id>@<version>"]'
```

- **Pinned versions.** Each episode is `<id>@<version>`. When the episode's
  owner launches a new version, loading refuses until you pin it, so scores
  of two versions are never mixed.
- **Five runs at once.** A Casuro key may hold 5 runs open. `vf-run` runs
  128 rollouts at once by default, so pass `-c 5` (or fewer). A sixth run is
  refused with "This key has 5 runs open".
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

## Check it

verifiers' own validator, without an agent:

```bash
vf-validate casuro-verifiers --runtime.type subprocess \
  --taskset.episodes '["<episode id>@<version>"]'
```

Pass `--runtime.type subprocess`: the validator's default is Prime's
sandboxes, which are billed. The noop check starts a run, leaves it
unopened and checks it scores 0 (it does). The gold check reports
`unchecked`: there is no model-free way to play an episode well. Each check
starts a real run on Casuro; an unopened run is not scored and costs no
judge call.

### Play it yourself

`scripts/live_run.py` runs one rollout through `vf-run` with you in the
agent's seat (no model, no Docker): it shows the run file the agent would
read, waits while you play the episode in your browser and hand in, then
prints the reward and every metric.

```bash
python scripts/live_run.py --episode <episode id>@<version>
```

`--checks-only` skips the judge. The run is charged to your organization
like any other.

## What does not fit verifiers

- **The work happens in a web page.** The model works the episode through
  the browser harness's tool, which shows it page text and the page's
  structure, not screenshots.
- **Not repeatable.** The people in an episode answer from a model, and the
  judge is a model: two runs of the same agent can score differently.
- **Not self-contained.** The episode runs on Casuro, so the machine
  running the agent needs network access to it.
- **The episode's clock is real time** from when the link is first opened.

## Tests

```bash
uv pip install -e ".[dev]"
pytest
```

The tests run against a fake of Casuro's API served on 127.0.0.1 and make
no other network calls. They include `vf-validate`, `vf-run` with a crashing
agent, and `scripts/live_run.py`, each run as you would run it.
