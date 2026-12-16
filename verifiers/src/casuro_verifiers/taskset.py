"""Casuro episodes as a verifiers taskset: one task per pinned episode.

One rollout:

1. `setup` (on the evaluator) starts a run of the task's version and writes
   its link and goal to `casuro/run.md` in the agent's working directory.
   The API key stays on the evaluator.
2. The agent opens the link in a browser and works the episode until it
   hands in.
3. `finalize` (on the evaluator) gives a running episode a moment to record
   its hand-in, then ends a run still open where it stands.
4. Scoring waits for Casuro's score: the overall score is the one reward,
   `casuro`; each rubric criterion, basic check and evaluator is a metric.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import verifiers.v1 as vf
from pydantic import Field

from casuro_verifiers import runs
from casuro_verifiers.api import OPEN_STATES, CasuroApi, Episode, Settings, find_episode, list_episodes

#: Where the run's link and goal are written, relative to the agent's working directory.
RUN_FILE = "casuro/run.md"

PROMPT = """You are working one episode of Casuro: a simulated workplace with its own apps \
(chat, mail, documents, calls) and the people in it.

The file {run_file} in your working directory has the link to the episode and your goal. \
Open the link in your browser and do the work there, in the page, with the people in it. \
Your work is scored on what you do in the page, not on your reply here.

The episode ends when you hand in your work in the page, or when its {minutes} minutes are up. \
Hand in before you stop. Then reply with one line saying what you did."""


class CasuroData(vf.TaskData):
    episode: str
    """The episode's id on Casuro, looked up once at load when it was pinned by its public slug,
    so a rename does not break the task."""
    version: str
    """The episode version this task runs, and the only one it will run: pinned, or the current
    one when the taskset was loaded."""
    goal: str = ""
    minutes: int = 0
    criteria: list[dict[str, Any]] = Field(default_factory=list)
    """The rubric's criteria: id, title, weight."""


class CasuroState(vf.State):
    score: dict[str, Any] | None = None
    """The settled score, read once and shared by the reward and the metrics."""


class CasuroTaskConfig(vf.TaskConfig):
    label: str = "verifiers"
    """Each run's name on Casuro; the trace id is appended."""
    evaluators: list[str] | None = None
    """Score with fewer evaluators, e.g. ["basic_checks"] to skip the judge and its cost."""
    handin_grace_s: float = 10.0
    """How long finalize lets a running episode record a hand-in before ending it."""
    score_timeout_s: float = 900.0
    """How long scoring waits for Casuro's score before it fails the rollout."""
    poll_s: float = 3.0
    agent_grace_s: float = 300.0
    """How long past the episode's minutes the agent may go on before verifiers stops it (finalize
    and scoring still run). Neither verifiers nor the browser-use harness bounds an agent by itself,
    and an agent still at work after its run has ended spends model tokens on nothing.
    `--env.agent.timeout.rollout` overrides it."""


def goal_text(episode: Episode) -> str:
    lines = [episode.headline] if episode.headline else []
    lines += [f"- {fact}" for fact in episode.facts]
    return "\n".join(lines)


def run_file(link: str, data: CasuroData) -> str:
    return (
        f"# {data.name}\n\n"
        f"Link: {link}\n\n"
        # The run page's own instructions for an agent (apps/web/src/app/run/[token]/agent.md).
        f"How the page works: {link.rstrip('/')}/agent.md\n\n"
        f"Time: {data.minutes} minutes, from when the link is first opened.\n\n"
        f"## Goal\n\n{data.goal}\n"
    )


def not_listed(pinned: str, listed: list[Episode]) -> str:
    """Why `pinned` names none of the key's episodes, and what does name one."""
    if not listed:
        return (
            f"Episode {pinned} cannot be run with this key: its organization has no launched episode "
            "and none licensed to it (GET /episodes lists none)"
        )
    names = ", ".join(f"{e.id} ({e.name})" for e in listed)
    slugs = "" if any(e.slug for e in listed) else "; Casuro's API does not list public slugs yet, so name it by its id"
    return f"Episode {pinned} is not launched for, or licensed to, this key's organization. It can run: {names}{slugs}"


def criteria_scores(evaluators: list[dict[str, Any]]) -> dict[str, float]:
    """Each criterion's score: the plain mean of the evaluators that scored it."""
    seen: dict[str, list[float]] = {}
    for evaluator in evaluators:
        if evaluator.get("status") != "done":
            continue
        for criterion, value in (evaluator.get("criteria") or {}).items():
            seen.setdefault(criterion, []).append(float(value))
    return {criterion: sum(values) / len(values) for criterion, values in seen.items()}


def agent_timeout(minutes: int, grace_s: float) -> vf.TaskTimeout:
    """The agent's time: the episode's minutes and a grace, counted from when the agent starts.
    An episode whose minutes are not known leaves it unbounded."""
    return vf.TaskTimeout(agent=minutes * 60 + grace_s) if minutes > 0 else vf.TaskTimeout()


class ScoringFailed(RuntimeError):
    """Casuro could not score the run. Raised, not scored 0: it is not the agent's fault."""


class CasuroTask(vf.Task[CasuroData, CasuroState, CasuroTaskConfig]):
    @staticmethod
    def _casuro(trace: vf.Trace) -> dict[str, Any]:
        info = trace.info.get("casuro")
        if not isinstance(info, dict) or not info.get("run_id"):
            raise RuntimeError("No Casuro run was started for this trace")
        return info

    async def setup(self, trace: vf.Trace, runtime: vf.Runtime) -> None:
        settings = Settings.from_env()
        # A retried attempt starts a new run: the attempt before it may have left one open.
        await runs.abandon(list(runs.episode_runs.get() or []))
        label = f"{self.config.label} {trace.id[:12]}"
        async with CasuroApi(settings) as api:
            started = await api.start_run(self.data.episode, self.data.version, label, self.config.evaluators)
        run_id = started["runId"]
        runs.opened(run_id, settings)
        trace.info["casuro"] = {
            "run_id": run_id,
            "episode": self.data.episode,
            "version": self.data.version,
            "label": label,
        }
        await runtime.write(RUN_FILE, run_file(started["url"], self.data).encode())

    async def finalize(self, trace: vf.Trace, runtime: vf.Runtime) -> None:
        run_id = self._casuro(trace)["run_id"]
        async with CasuroApi(Settings.from_env()) as api:
            run = await api.run(run_id)
            deadline = time.monotonic() + self.config.handin_grace_s
            # An agent that just handed in may not be recorded yet.
            while run["state"] == "running" and time.monotonic() < deadline:
                await asyncio.sleep(self.config.poll_s)
                run = await api.run(run_id)
            if run["state"] == "issued":
                # The API cannot tell these apart: the page refuses to open a run its
                # organization cannot pay for, and the run stays issued.
                runs.log.warning(
                    "Casuro run %s was never opened: the agent did not open its link, or Casuro refused to open it "
                    "(for example, the organization is out of credits). It scores 0.",
                    run_id,
                )
            if run["state"] in OPEN_STATES:
                await api.abandon(run_id)
        runs.closed(run_id)

    async def validate(self, runtime: vf.Runtime) -> bool | None:
        # No model-free way to play an episode well, so there is no gold check.
        return None

    async def _settled(self, trace: vf.Trace) -> dict[str, Any]:
        """The run's final score, waited for once per trace."""
        cached = getattr(trace.state, "score", None)
        if cached is not None:
            return cached
        info = self._casuro(trace)
        run_id = info["run_id"]
        deadline = time.monotonic() + self.config.score_timeout_s
        async with CasuroApi(Settings.from_env()) as api:
            while True:
                scored = await api.score(run_id)
                state = scored.get("state")
                evaluators = list(scored.get("evaluators") or [])
                if state == "expired":
                    # Not scored. Almost always a link never opened; a run under way that a member
                    # of the organization withdrew in Casuro is too, and says so.
                    run = await api.run(run_id)
                    info["ended"] = run.get("endedReason") or "never_opened"
                    break
                if state == "finished" and evaluators and not scored.get("pending"):
                    run = await api.run(run_id)
                    info["ended"] = run.get("endedReason", "handed_in")
                    # The build the run took, as Casuro recorded it.
                    info["version"] = run.get("version") or info["version"]
                    break
                if time.monotonic() >= deadline:
                    info["pending"] = scored.get("pending", [])
                    raise ScoringFailed(
                        f"Run {run_id} was not scored within {self.config.score_timeout_s:.0f} s "
                        f"(state {state}, waiting for {scored.get('pending')})"
                    )
                await asyncio.sleep(self.config.poll_s)
        info["overall"] = scored.get("overall")
        info["evaluators"] = scored.get("evaluators") or []
        if state == "finished" and scored.get("overall") is None:
            errors = [e.get("error") for e in info["evaluators"] if e.get("status") == "failed"]
            raise ScoringFailed(f"Every scorer of run {run_id} failed: {errors}")
        if isinstance(trace.state, CasuroState):
            # A trace read back from disk (Task.rescore) has a plain State and asks again.
            trace.state.score = scored
        return scored

    @vf.reward
    async def casuro(self, trace: vf.Trace) -> float:
        """The run's overall score, 0 to 1. A link never opened scores 0."""
        scored = await self._settled(trace)
        return 0.0 if scored.get("state") == "expired" else float(scored["overall"])

    @vf.metric
    async def scores(self, trace: vf.Trace) -> dict[str, float]:
        """`criterion/<id>`, `check/<id>` (1 passed, 0 not) and `evaluator/<kind>`."""
        scored = await self._settled(trace)
        evaluators = list(scored.get("evaluators") or [])
        found = {f"criterion/{c}": v for c, v in criteria_scores(evaluators).items()}
        for evaluator in evaluators:
            if evaluator.get("status") != "done":
                continue
            kind = (evaluator.get("evaluator") or {}).get("kind", "unknown")
            if evaluator.get("overall") is not None:
                found[f"evaluator/{kind}"] = float(evaluator["overall"])
            for check in evaluator.get("checks") or []:
                found[f"check/{check['id']}"] = 1.0 if check.get("passed") else 0.0
        return found


class CasuroConfig(vf.TasksetConfig):
    episodes: list[str] = Field(default_factory=list)
    """The episodes to load, each `<episode id>[@<version>]` (a public slug works too once Casuro's
    API lists slugs). Without a version, the current one when the taskset is loaded. A task runs
    only that one version."""
    task: CasuroTaskConfig = CasuroTaskConfig()


def parse_pins(pins: list[str]) -> list[tuple[str, str | None]]:
    """`episode[@version]` into pairs. An episode is its id (or a slug the API lists); no version: the current one."""
    found: list[tuple[str, str | None]] = []
    for item in pins:
        episode, sep, version = item.strip().partition("@")
        if not episode or (sep and not version):
            raise ValueError(f"episodes: {item!r} must be <episode id>, optionally @<version>")
        found.append((episode, version or None))
    return found


class CasuroTaskset(vf.Taskset[CasuroTask, CasuroConfig]):
    def load(self) -> list[CasuroTask]:
        pins = parse_pins(self.config.episodes)
        if not pins:
            raise ValueError(
                "Pin at least one episode: taskset.episodes, each <episode id>[@<version>] (vf-run: --env.taskset.episodes)"
            )
        listed = list_episodes(Settings.from_env())
        tasks = []
        for pinned, version in pins:
            episode = find_episode(listed, pinned)
            if episode is None:
                raise ValueError(not_listed(pinned, listed))
            if version is not None and episode.version != version:
                # Scores of two versions are never mixed: pin the new one to run it.
                raise ValueError(f"Episode {pinned} runs at version {episode.version}, not the pinned {version}")
            data = CasuroData(
                id=episode.id,
                name=episode.name,
                # Its id, whatever the pin named it by.
                episode=episode.id,
                # Pinned, or the current one, resolved here once: every run of this task is started at it.
                version=episode.version,
                goal=goal_text(episode),
                minutes=episode.minutes,
                criteria=[{"id": c.get("id"), "title": c.get("title"), "weight": c.get("weight")} for c in episode.criteria],
                prompt=PROMPT.format(run_file=RUN_FILE, minutes=episode.minutes),
                timeout=agent_timeout(episode.minutes, self.config.task.agent_grace_s),
            )
            tasks.append(CasuroTask(data, self.config.task))
        return tasks
