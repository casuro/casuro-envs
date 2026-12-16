"""The Casuro sidecar of a Harbor task: the one holder of the API key.

It runs as the `casuro` service beside the agent's container (`main`) and
starts at most one run of one pinned episode version:

    GET  /             starts the run on the first visit and redirects to its link
    GET  /run          the run's link, goal and state as JSON (starts it too)
    POST /close        the agent phase is over: end the run and wait for its score
                       (loopback only: Harbor's collect hook runs it inside this container)
    GET  /reward.json  the trial's reward, for tests/test.sh; refused before /close
    GET  /casuro.json  the run's details: criteria, evaluators, evidence, version
    GET  /health       for the compose healthcheck

The key is read from the environment and only ever sent to Casuro's API. No
answer of this server carries it, and the agent's container never sees it.

    python sidecar.py serve     run the server (the container's command)
    python sidecar.py health    exit 0 when the server answers
    python sidecar.py close     ask the server to close and print the result
"""

from __future__ import annotations

import html
import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from casuro_api import CasuroApi, CasuroApiError, Episode, api_address, find_episode

log = logging.getLogger("casuro-sidecar")

OPEN_STATES = ("issued", "running")
#: Statuses worth asking again: the API or its host could not answer this once.
TRANSIENT = (0, 429, 500, 502, 503, 504)


def transient(error: CasuroApiError) -> bool:
    return error.status in TRANSIENT


def _number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


@dataclass
class Config:
    api_url: str = ""
    api_key: str = ""
    episode: str = ""
    version: str = ""
    #: The run's name on Casuro.
    label: str = "Harbor"
    #: Score with fewer evaluators, e.g. ["basic_checks"]; None scores with all of the episode's.
    evaluators: list[str] | None = None
    #: How long a running episode gets to record its hand-in once the agent phase is over.
    handin_grace_s: float = 10.0
    #: How long the score may take once the run has ended.
    score_timeout_s: float = 900.0
    poll_s: float = 3.0
    port: int = 8080
    out_dir: Path = field(default_factory=lambda: Path("/casuro/out"))

    @classmethod
    def from_env(cls) -> Config:
        evaluators = [e.strip() for e in os.environ.get("CASURO_EVALUATORS", "").split(",") if e.strip()]
        return cls(
            api_url=os.environ.get("CASURO_API_URL", "").strip(),
            api_key=os.environ.get("CASURO_API_KEY", "").strip(),
            episode=os.environ.get("CASURO_EPISODE", "").strip(),
            version=os.environ.get("CASURO_VERSION", "").strip(),
            label=os.environ.get("CASURO_RUN_LABEL", "").strip() or "Harbor",
            evaluators=evaluators or None,
            handin_grace_s=_number("CASURO_HANDIN_GRACE_S", 10.0),
            score_timeout_s=_number("CASURO_SCORE_TIMEOUT_S", 900.0),
            poll_s=_number("CASURO_POLL_S", 3.0),
            port=int(_number("CASURO_SIDECAR_PORT", 8080)),
            out_dir=Path(os.environ.get("CASURO_OUT_DIR", "").strip() or "/casuro/out"),
        )

    def check(self) -> None:
        missing = [
            name
            for name, value in (
                ("CASURO_API_KEY", self.api_key),
                ("CASURO_EPISODE", self.episode),
                ("CASURO_VERSION", self.version),
            )
            if not value
        ]
        if missing:
            raise ValueError(f"Not set: {', '.join(missing)}")


class Refused(Exception):
    """A request this sidecar will not serve in its current phase."""


class ScoringFailed(Exception):
    """The run ended but no score came: every scorer failed, or the wait ran out."""


def preflight(config: Config, api: CasuroApi) -> Episode:
    """Before the sidecar reports healthy: the key works and the pinned episode runs at the pinned version.

    A trial that would only ever be refused a run fails here, before the agent
    starts and spends anything, instead of after its whole time limit with a 0."""
    try:
        listed = api.episodes()
    except CasuroApiError as error:
        if error.status == 401:
            raise ValueError(f"Casuro refused CASURO_API_KEY at {api_address(config.api_url)}: {error.message}") from None
        raise ValueError(f"Could not list episodes at {api_address(config.api_url)}: {error}") from None
    episode = find_episode(listed, config.episode)
    if episode is None:
        raise ValueError(f"Episode {config.episode} is not launched for, or licensed to, this key's organization")
    if episode.version != config.version:
        raise ValueError(
            f"Episode {config.episode} now runs at version {episode.version}, not the pinned {config.version}: "
            "generate the task again to take the new version"
        )
    return episode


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


def check_results(evaluators: list[dict[str, Any]]) -> dict[str, float]:
    """Each basic check, 1 when it passed and 0 when it did not."""
    found: dict[str, float] = {}
    for evaluator in evaluators:
        if evaluator.get("status") != "done":
            continue
        for check in evaluator.get("checks") or []:
            found[str(check["id"])] = 1.0 if check.get("passed") else 0.0
    return found


def settled(scored: dict[str, Any]) -> bool:
    """Whether a score response is final: the run is over and nothing is still pending."""
    if scored.get("state") == "expired":
        return True
    return scored.get("state") == "finished" and not scored.get("pending") and bool(scored.get("evaluators"))


def reward_of(scored: dict[str, Any], run: dict[str, Any]) -> tuple[dict[str, float], dict[str, Any]]:
    """`reward.json` (flat, numbers only, with a `reward` key) and the details beside it."""
    if scored.get("state") == "expired":
        # The link was never opened: nothing was done, and nothing is scored.
        return {"reward": 0.0}, {"ended": "never_opened", "overall": 0.0}
    evaluators = list(scored.get("evaluators") or [])
    if scored.get("overall") is None:
        failures = [f"{e['evaluator']['kind']}: {e.get('error') or e.get('status')}" for e in evaluators]
        raise ScoringFailed(f"Every scorer of run {run.get('runId')} failed ({'; '.join(failures)})")
    criteria = criteria_scores(evaluators)
    checks = check_results(evaluators)
    reward: dict[str, float] = {"reward": float(scored["overall"])}
    reward.update({f"criterion/{key}": value for key, value in sorted(criteria.items())})
    reward.update({f"check/{key}": value for key, value in sorted(checks.items())})
    details = {
        "ended": run.get("endedReason", "handed_in"),
        "overall": float(scored["overall"]),
        "criteria": criteria,
        "checks": checks,
        "evaluators": evaluators,
    }
    return reward, details


class Sidecar:
    """One run, from the first visit to its score. Every method is safe to call from any thread."""

    def __init__(
        self,
        config: Config,
        api: CasuroApi,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.config = config
        self.api = api
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._episode: Episode | None = None
        self._run: dict[str, Any] | None = None
        self._closed = False
        self._ended = False
        self._done = threading.Event()
        self._reward: dict[str, float] | None = None
        self._details: dict[str, Any] | None = None
        self._error: str | None = None
        #: Why the run could not be started, when Casuro refused it.
        self._start_error: str | None = None

    # -- the agent phase ------------------------------------------------------

    def ensure_run(self) -> dict[str, Any]:
        """The run, started on the first call. Refused once the agent phase is over."""
        with self._lock:
            if self._closed:
                raise Refused("The agent phase is over; this trial's run can no longer be opened")
            if self._run is None:
                try:
                    # The generator pins the episode's id; a slug is looked up the same way.
                    episode = find_episode(self.api.episodes(), self.config.episode)
                    if episode is None:
                        raise Refused(
                            f"Episode {self.config.episode} is not launched for, or licensed to, this key's organization"
                        )
                    # Started by its id, which every version of the API takes. The API refuses
                    # the run if the build a run takes now is not the pinned version.
                    started = self.api.start_run(episode.id, self.config.version, self.config.label, self.config.evaluators)
                except (Refused, CasuroApiError) as error:
                    # The trial then ends in an error, not in a 0 the agent never earned.
                    self._start_error = str(error)
                    raise
                self._episode = episode
                self._run = started
                log.info("Started run %s", started["runId"])
            return self._run

    def describe(self) -> dict[str, Any]:
        """The run as `GET /run` shows it, with its state on Casuro now."""
        started = self.ensure_run()
        episode = self._episode
        assert episode is not None
        state: str | None = None
        try:
            state = self.api.run(started["runId"]).get("state")
        except CasuroApiError as error:
            log.warning("Could not read run %s: %s", started["runId"], error.message)
        return {
            "runId": started["runId"],
            "url": started["url"],
            "expiresAt": started.get("expiresAt"),
            "episode": self.config.episode,
            "episodeName": episode.name,
            "version": self.config.version,
            "minutes": episode.minutes,
            "goal": goal_text(episode),
            "state": state,
            "closed": self._closed,
        }

    # -- after the agent phase ------------------------------------------------

    def close(self) -> None:
        """Ends the agent phase once; the run is ended and scored in the background."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        threading.Thread(target=self._finish, name="casuro-finish", daemon=True).start()

    @property
    def closed(self) -> bool:
        return self._closed

    def wait(self, timeout_s: float | None = None) -> tuple[dict[str, float], dict[str, Any]]:
        """The reward and its details, once settled. Raises Refused before close, ScoringFailed on failure."""
        if not self._closed:
            raise Refused("The agent phase is not over yet")
        if not self._done.wait(timeout_s):
            raise TimeoutError("Still waiting for the run's score")
        if self._error is not None:
            raise ScoringFailed(self._error)
        assert self._reward is not None and self._details is not None
        return self._reward, self._details

    def _finish(self) -> None:
        try:
            reward, details = self._end_and_score()
            self._reward, self._details = reward, details
            self._write("reward.json", reward)
            self._write("casuro.json", details)
            log.info("Run scored: reward %s", reward["reward"])
        except (ScoringFailed, CasuroApiError) as error:
            self._error = str(error)
            self._write("error.json", {"error": self._error})
            log.error("No reward: %s", self._error)
        except Exception as error:  # a bug here must still release whoever waits
            self._error = f"{type(error).__name__}: {error}"
            log.exception("No reward")
        finally:
            self._done.set()

    def _end_and_score(self) -> tuple[dict[str, float], dict[str, Any]]:
        with self._lock:
            started = self._run
        base = {"episode": self.config.episode, "pinnedVersion": self.config.version, "label": self.config.label}
        if started is None:
            if self._start_error is not None:
                raise ScoringFailed(f"Casuro refused to start the run: {self._start_error}")
            # The agent never opened the page, so no run was started: nothing to score.
            return {"reward": 0.0}, {**base, "runId": None, "ended": "never_opened", "overall": 0.0}
        run_id = started["runId"]
        # Every call from here on reads, or abandons a run (which changes nothing twice):
        # a call the API could not answer once is asked again until the score's deadline.
        last = self._clock() + self.config.handin_grace_s + self.config.score_timeout_s
        run = self._steady(lambda: self.api.run(run_id), last)
        deadline = self._clock() + self.config.handin_grace_s
        # A running agent may have just handed in; give the record a moment to say so.
        while run["state"] == "running" and self._clock() < deadline:
            self._sleep(self.config.poll_s)
            run = self._steady(lambda: self.api.run(run_id), last)
        if run["state"] in OPEN_STATES:
            self._steady(lambda: self.api.abandon(run_id), last)
        self._ended = True
        deadline = self._clock() + self.config.score_timeout_s
        while True:
            scored = self._steady(lambda: self.api.score(run_id), deadline)
            if settled(scored):
                break
            if self._clock() >= deadline:
                raise ScoringFailed(
                    f"Run {run_id} was not scored within {self.config.score_timeout_s:.0f} s "
                    f"(still pending: {', '.join(scored.get('pending') or []) or 'nothing queued'})"
                )
            self._sleep(self.config.poll_s)
        run = self._steady(lambda: self.api.run(run_id), deadline + 60)
        reward, details = reward_of(scored, run)
        # The build the run took, as Casuro recorded it.
        return reward, {**base, "runId": run_id, "version": run.get("version"), **details}

    def _steady(self, call: Callable[[], dict[str, Any]], deadline: float) -> dict[str, Any]:
        """`call`'s answer, asked again while the API cannot answer (a timeout, a 502) and time is left."""
        while True:
            try:
                return call()
            except CasuroApiError as error:
                if not transient(error) or self._clock() >= deadline:
                    raise
                log.warning("Casuro did not answer (%s); asking again", error.message)
                self._sleep(self.config.poll_s)

    def shutdown(self) -> None:
        """The container is stopping: a run still open is abandoned, never left behind."""
        with self._lock:
            started = self._run
            if started is None or self._ended:
                return
            self._ended = True
        try:
            if self.api.run(started["runId"])["state"] in OPEN_STATES:
                self.api.abandon(started["runId"])
                log.info("Abandoned run %s on shutdown", started["runId"])
        except CasuroApiError as error:
            log.warning("Could not abandon run %s: %s", started["runId"], error.message)

    def _write(self, name: str, body: dict[str, Any]) -> None:
        try:
            self.config.out_dir.mkdir(parents=True, exist_ok=True)
            (self.config.out_dir / name).write_text(json.dumps(body, indent=2) + "\n")
        except OSError as error:
            log.warning("Could not write %s: %s", name, error)


# -- HTTP ---------------------------------------------------------------------

LOOPBACK = ("127.0.0.1", "::1")


def make_handler(sidecar: Sidecar, wait_s: float) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "casuro-sidecar"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
            log.info("%s %s", self.address_string(), format % args)

        def _send(
            self, status: int, body: Any, *, content_type: str = "application/json", headers: dict[str, str] | None = None
        ) -> None:
            data = (json.dumps(body) if content_type == "application/json" else str(body)).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _fail(self, status: int, message: str) -> None:
            self._send(status, {"error": message})

        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            path = urlsplit(self.path).path
            try:
                if path == "/health":
                    self._send(200, {"ok": True})
                elif path == "/":
                    url = sidecar.ensure_run()["url"]
                    link = html.escape(url)
                    page = f'<!doctype html><meta charset="utf-8"><title>Casuro</title><a href="{link}">Open the episode</a>\n'
                    self._send(302, page, content_type="text/html; charset=utf-8", headers={"Location": url})
                elif path == "/run":
                    self._send(200, sidecar.describe())
                elif path in ("/reward.json", "/casuro.json"):
                    reward, details = sidecar.wait(wait_s)
                    self._send(200, reward if path == "/reward.json" else details)
                else:
                    self._fail(404, "Not found")
            except Refused as error:
                self._fail(409, str(error))
            except TimeoutError as error:
                self._fail(504, str(error))
            except (ScoringFailed, CasuroApiError) as error:
                self._fail(502, str(error))

        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            parts = urlsplit(self.path)
            if parts.path != "/close":
                self._fail(404, "Not found")
                return
            if self.client_address[0] not in LOOPBACK:
                # Only Harbor's collect hook, run inside this container, ends the agent phase.
                self._fail(403, "Only this container may close the agent phase")
                return
            sidecar.close()
            if "wait=1" not in parts.query.split("&"):
                self._send(202, {"closed": True})
                return
            try:
                reward, _ = sidecar.wait(wait_s)
                self._send(200, reward)
            except TimeoutError as error:
                self._fail(504, str(error))
            except ScoringFailed as error:
                self._fail(502, str(error))

    return Handler


def make_server(sidecar: Sidecar, host: str = "0.0.0.0", port: int | None = None) -> ThreadingHTTPServer:
    # Long enough for any score: one request may wait for it in full.
    wait_s = sidecar.config.handin_grace_s + sidecar.config.score_timeout_s + 60
    server = ThreadingHTTPServer((host, sidecar.config.port if port is None else port), make_handler(sidecar, wait_s))
    server.daemon_threads = True
    return server


# -- the command line ---------------------------------------------------------


def _local(path: str, method: str = "GET", timeout_s: float = 5.0) -> tuple[int, str]:
    port = int(_number("CASURO_SIDECAR_PORT", 8080))
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def serve() -> None:
    config = Config.from_env()
    config.check()
    api = CasuroApi(config.api_url, config.api_key)
    episode = preflight(config, api)
    log.info("Key accepted; %s runs at the pinned version", episode.name)
    sidecar = Sidecar(config, api)
    server = make_server(sidecar)

    def stop(signum: int, frame: Any) -> None:
        sidecar.shutdown()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("Serving episode %s at version %s on port %s", config.episode, config.version, config.port)
    server.serve_forever()
    server.server_close()


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stderr)
    # One line per score poll is noise; the sidecar logs what matters itself.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    command = argv[1] if len(argv) > 1 else "serve"
    if command == "serve":
        try:
            serve()
        except ValueError as error:
            log.error("%s", error)
            return 2
        return 0
    if command == "health":
        try:
            status, _ = _local("/health", timeout_s=3)
        except OSError:
            return 1
        return 0 if status == 200 else 1
    if command == "close":
        timeout = _number("CASURO_HANDIN_GRACE_S", 10.0) + _number("CASURO_SCORE_TIMEOUT_S", 900.0) + 90
        status, body = _local("/close?wait=1", method="POST", timeout_s=timeout)
        print(body)
        return 0 if status == 200 else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
