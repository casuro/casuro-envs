"""One Casuro episode as an OpenEnv environment.

A session is one run at a time:

- `reset(episode=...)` starts a run of a pinned episode and returns the link
  and the goal. A pin names the episode by its id or its public slug; its
  first run looks it up and keeps its id, so a rename does not break the pin.
  An episode pinned without a version runs at the version its first run
  took, for as long as the server runs. The caller's agent opens the link in
  its own browser and works the episode there.
- `step(finish)` waits for the run to be handed in and scored, and returns
  `done`, the score as `reward`, and each criterion's score in `metadata`.
- `step(abandon)`, a new `reset`, or the session closing ends a run that is
  still open, so a crashed agent never leaves one behind.

The API key lives on this server only and is never sent to the caller.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from openenv.core.env_server.interfaces import Environment
from openenv.core.env_server.types import EnvironmentMetadata

try:
    from ..casuro_api import CasuroApi, CasuroApiError, Episode, find_episode
    from ..models import EpisodeAction, EpisodeObservation, EpisodeState
except ImportError:  # run from the package folder (uvicorn server.app:app)
    from casuro_api import CasuroApi, CasuroApiError, Episode, find_episode  # type: ignore[no-redef]
    from models import EpisodeAction, EpisodeObservation, EpisodeState  # type: ignore[no-redef]

log = logging.getLogger(__name__)

ENV_NAME = "casuro_episodes"
ENV_VERSION = "0.1.0"

OPEN_STATES = ("issued", "running")


def _number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


def parse_pins(raw: str) -> list[tuple[str, str | None]]:
    """`episode[@version],...` into pairs. An episode is its id or its public slug; no version: the current one."""
    pins: list[tuple[str, str | None]] = []
    for item in (part.strip() for part in raw.split(",")):
        if not item:
            continue
        episode, sep, version = item.partition("@")
        if not episode or (sep and not version):
            raise ValueError(f"CASURO_EPISODES: {item!r} must be <episode id or slug>, optionally @<version>")
        pins.append((episode, version or None))
    return pins


@dataclass(frozen=True)
class Resolved:
    """What a pin came to at its first run: the episode's id, and the version its runs take."""

    id: str
    version: str


#: Each pin as its first run resolved it, by API address and pin, shared by every session of
#: this server: a renamed episode keeps its pin, and its runs never mix two versions.
_resolved: dict[tuple[str, str], Resolved] = {}
_resolving = threading.Lock()


def resolve(api_url: str, pinned: str, version: str | None, episodes: list[Episode]) -> tuple[Episode, str]:
    """The listed episode a pin names and the version to run it at.

    The first run finds the episode by id or by public slug and keeps its id; later runs find it
    by that id. A pin without a version keeps the version listed at that first run."""
    with _resolving:
        known = _resolved.get((api_url, pinned))
        listed = find_episode(episodes, known.id if known else pinned)
        if listed is None:
            raise ValueError(f"Episode {pinned} is not launched for, or licensed to, this key's organization")
        if known is None:
            known = _resolved[(api_url, pinned)] = Resolved(listed.id, version or listed.version)
    if version is None and known.version != listed.version:
        # Scores from two versions are never mixed: a restart takes the new one.
        raise ValueError(
            f"Episode {pinned} moved from version {known.version} to {listed.version} while this server ran: "
            "restart it to run the new version"
        )
    return listed, version or known.version


@dataclass
class Config:
    api_url: str = ""
    api_key: str = ""
    #: The episodes this server runs (id or public slug), each at one version: pinned, or the current one.
    pins: list[tuple[str, str | None]] = field(default_factory=list)
    #: The label a run gets on Casuro when reset names none.
    label: str = "OpenEnv"
    #: How long `finish` waits for a running episode to be handed in before ending it.
    handin_grace_s: float = 10.0
    #: How long one `step` waits for a score (below the client's 60 s message timeout).
    step_wait_s: float = 45.0
    #: How long a run may take to be scored, over all `step` calls, before it is given up.
    score_timeout_s: float = 900.0
    poll_s: float = 2.0

    @classmethod
    def from_env(cls) -> Config:
        return cls(
            api_url=os.environ.get("CASURO_API_URL", "").strip(),
            api_key=os.environ.get("CASURO_API_KEY", "").strip(),
            pins=parse_pins(os.environ.get("CASURO_EPISODES", "")),
            label=os.environ.get("CASURO_RUN_LABEL", "").strip() or "OpenEnv",
            handin_grace_s=_number("CASURO_HANDIN_GRACE_S", 10.0),
            step_wait_s=_number("CASURO_STEP_WAIT_S", 45.0),
            score_timeout_s=_number("CASURO_SCORE_TIMEOUT_S", 900.0),
            poll_s=_number("CASURO_POLL_S", 2.0),
        )


def goal_text(episode: Episode) -> str:
    lines = [episode.headline] if episode.headline else []
    lines += [f"- {fact}" for fact in episode.facts]
    return "\n".join(lines)


def criteria_scores(evaluators: list[dict[str, Any]]) -> dict[str, float]:
    """Each criterion's score: the plain mean of the evaluators that scored it."""
    seen: dict[str, list[float]] = {}
    for evaluator in evaluators:
        if evaluator.get("status") != "done":
            continue
        for criterion, value in (evaluator.get("criteria") or {}).items():
            seen.setdefault(criterion, []).append(float(value))
    return {criterion: sum(values) / len(values) for criterion, values in seen.items()}


class CasuroEpisodeEnvironment(Environment[EpisodeAction, EpisodeObservation, EpisodeState]):
    # Each session holds its own run and its own HTTP client.
    SUPPORTS_CONCURRENT_SESSIONS = True

    def __init__(
        self,
        config: Config | None = None,
        api_factory: Callable[[Config], CasuroApi] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        # Cheap and without side effects: the server also makes one to answer /schema and /metadata.
        super().__init__()
        self._config = config
        self._api_factory = api_factory or (lambda c: CasuroApi(c.api_url, c.api_key))
        self._api: CasuroApi | None = None
        self._clock = clock
        self._sleep = sleep
        self._state = EpisodeState(episode_id=str(uuid4()))
        self._open: EpisodeObservation | None = None
        self._score_deadline = 0.0
        self._final: EpisodeObservation | None = None

    # -- plumbing -----------------------------------------------------------

    @property
    def config(self) -> Config:
        if self._config is None:
            self._config = Config.from_env()
        return self._config

    @property
    def api(self) -> CasuroApi:
        if self._api is None:
            self._api = self._api_factory(self.config)
        return self._api

    @property
    def state(self) -> EpisodeState:
        return self._state

    def get_metadata(self) -> EnvironmentMetadata:
        return EnvironmentMetadata(
            name=ENV_NAME,
            description=(
                "Casuro episodes: realistic office-work situations an agent works in its own "
                "browser, scored after it hands in. One step per episode."
            ),
            version=ENV_VERSION,
            author="Casuro",
            documentation_url="https://casuro.ai",
        )

    def _pin(self, episode: str | None) -> tuple[str, str | None]:
        pins = self.config.pins
        if not pins:
            raise ValueError("No episodes are pinned on this server (CASURO_EPISODES)")
        if episode is None:
            if len(pins) > 1:
                raise ValueError(f"Name an episode: reset(episode=...) one of {[p[0] for p in pins]}")
            return pins[0]
        for pin in pins:
            if pin[0] == episode:
                return pin
        raise ValueError(f"Episode {episode} is not pinned on this server")

    def _observation(self, **fields: Any) -> EpisodeObservation:
        base = self._open
        carried = (
            {
                "run_id": base.run_id,
                "url": base.url,
                "goal": base.goal,
                "episode": base.episode,
                "episode_name": base.episode_name,
                "version": base.version,
                "minutes": base.minutes,
                "expires_at": base.expires_at,
            }
            if base
            else {}
        )
        metadata = {"run_id": carried.get("run_id"), "episode": carried.get("episode"), "version": carried.get("version")}
        metadata.update(fields.pop("metadata", {}))
        return EpisodeObservation(**{**carried, **fields, "metadata": metadata})

    def _end_open_run(self) -> None:
        """Abandons the session's run if it is still open: a run is never left behind."""
        if self._open is None or self._state.phase != "open":
            return
        try:
            self.api.abandon(self._open.run_id)
        except CasuroApiError as error:
            log.warning("Could not abandon run %s: %s", self._open.run_id, error.message)
        self._state.phase = "done"

    # -- the OpenEnv interface ---------------------------------------------

    def reset(
        self,
        seed: int | None = None,
        episode_id: str | None = None,
        episode: str | None = None,
        label: str | None = None,
        evaluators: list[str] | None = None,
        **kwargs: Any,
    ) -> EpisodeObservation:
        """Starts a run. `seed` is accepted and ignored: the people in an episode answer from a model."""
        self._end_open_run()
        self._open = None
        self._final = None
        pinned, pinned_version = self._pin(episode)
        listed, version = resolve(self.config.api_url, pinned, pinned_version, self.api.episodes())
        # By its id, whatever the pin named it by. The API refuses the run if the build a run
        # takes now is not this version.
        started = self.api.start_run(listed.id, version, label or self.config.label, evaluators)
        self._state = EpisodeState(
            episode_id=episode_id or started["runId"],
            step_count=0,
            run_id=started["runId"],
            episode=listed.id,
            version=version,
            phase="open",
        )
        self._open = EpisodeObservation(
            run_id=started["runId"],
            url=started["url"],
            goal=goal_text(listed),
            episode=listed.id,
            episode_name=listed.name,
            version=version,
            minutes=listed.minutes,
            expires_at=started.get("expiresAt"),
        )
        return self._observation(
            state="issued",
            done=False,
            reward=None,
            metadata={
                "criteria": [{"id": c.get("id"), "title": c.get("title"), "weight": c.get("weight")} for c in listed.criteria],
                "evaluators": [e.get("kind") for e in listed.evaluators] if evaluators is None else evaluators,
            },
        )

    def step(self, action: EpisodeAction, timeout_s: float | None = None, **kwargs: Any) -> EpisodeObservation:
        if self._open is None:
            raise RuntimeError("No run: call reset first")
        self._state.step_count += 1
        if self._final is not None:
            return self._final
        if self._state.phase == "open":
            self._close_run(action.command)
        wait = self.config.step_wait_s if timeout_s is None else timeout_s
        return self._await_score(wait)

    def close(self) -> None:
        self._end_open_run()
        if self._api is not None:
            self._api.close()
            self._api = None

    # -- finishing a run ----------------------------------------------------

    def _close_run(self, command: str) -> None:
        """Ends the run's open phase: handed in, or ended where it stands."""
        run_id = self._open.run_id  # type: ignore[union-attr]
        if command == "finish":
            run = self.api.run(run_id)
            deadline = self._clock() + self.config.handin_grace_s
            # A running agent may have just handed in; give the record a moment to say so.
            while run["state"] == "running" and self._clock() < deadline:
                self._sleep(self.config.poll_s)
                run = self.api.run(run_id)
            if run["state"] in OPEN_STATES:
                self.api.abandon(run_id)
        else:
            self.api.abandon(run_id)
        self._state.phase = "scoring"
        self._score_deadline = self._clock() + self.config.score_timeout_s

    def _await_score(self, wait_s: float) -> EpisodeObservation:
        run_id = self._open.run_id  # type: ignore[union-attr]
        until = min(self._clock() + max(wait_s, 0.0), self._score_deadline)
        while True:
            scored = self.api.score(run_id)
            final = self._final_from(scored)
            if final is not None:
                self._final = final
                self._state.phase = "done"
                return final
            if self._clock() >= self._score_deadline:
                self._final = self._observation(
                    state="ended",
                    done=True,
                    reward=None,
                    metadata={"error": "score_timeout", "pending": scored.get("pending", [])},
                )
                self._state.phase = "done"
                return self._final
            if self._clock() >= until:
                return self._observation(
                    state="scoring",
                    done=False,
                    reward=None,
                    metadata={"pending": scored.get("pending", [])},
                )
            self._sleep(self.config.poll_s)

    def _final_from(self, scored: dict[str, Any]) -> EpisodeObservation | None:
        """The last observation of a run, once its score is settled; None while it is not."""
        state = scored.get("state")
        evaluators = list(scored.get("evaluators") or [])
        if state == "expired":
            # The link was never opened: nothing was done, and nothing is scored.
            return self._observation(state="ended", done=True, reward=0.0, metadata={"ended": "never_opened"})
        if state != "finished" or scored.get("pending") or not evaluators:
            # Still running, still being scored, or finished with its scoring not queued yet.
            return None
        run = self.api.run(self._open.run_id)  # type: ignore[union-attr]
        details = {
            "ended": run.get("endedReason", "handed_in"),
            "overall": scored.get("overall"),
            "criteria": criteria_scores(evaluators),
            "evaluators": evaluators,
            # The build the run took, as Casuro recorded it.
            "version": run.get("version") or self._state.version,
        }
        if scored.get("overall") is None:
            return self._observation(state="ended", done=True, reward=None, metadata={**details, "error": "scoring_failed"})
        return self._observation(state="scored", done=True, reward=float(scored["overall"]), metadata=details)
