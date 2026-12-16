"""A fake of Casuro's environment API (/api/env/v1), enough to drive the sidecar.

Usable in process (`transport()`, an httpx MockTransport) or over HTTP
(`serve()`), the second for a Harbor trial against it in Docker. Over HTTP,
opening a run's link plays the episode: `GET /run/<token>` opens it, and
`GET /run/<token>?handin=1` hands it in, as a player on the page would.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

KEY = "csr_test_secret_key_0123456789"
EPISODE = "ep_helpdesk"
#: The episode's public slug, which the API lists and takes in place of its id.
SLUG = "first-hour"
VERSION = "hash-1"
PREFIX = "/api/env/v1"


@dataclass
class FakeRun:
    id: str
    label: str
    evaluators: list[str] | None
    state: str = "issued"  # issued, running, finished, expired
    ended_reason: str | None = None
    scores: list[dict[str, Any]] = field(default_factory=list)


class FakeCasuro:
    def __init__(self, launched_version: str = VERSION, link_base: str = "https://app.example"):
        self.launched_version = launched_version
        self.link_base = link_base
        self.runs: dict[str, FakeRun] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.seen_keys: set[str] = set()
        #: Score polls that still answer "pending" before the scorers settle.
        self.score_polls_until_done = 0
        self.judge_fails = False
        #: Set: the scorers never answer.
        self.never_scores = False
        self.open_limit = 5
        #: Unset: the API as production serves it before slugs (no `slug` listed, ids only).
        self.slugs = True
        #: The next calls on a run that answer 502, as a host between the API and its caller may.
        self.flaky_run_calls = 0
        self._lock = threading.Lock()

    # -- what a player and the scorers do to a run ----------------------------

    def open(self, run_id: str) -> None:
        run = self.runs[run_id]
        if run.state == "issued":
            run.state = "running"

    def hand_in(self, run_id: str) -> None:
        run = self.runs[run_id]
        run.state = "finished"
        self._queue_scores(run)

    def _queue_scores(self, run: FakeRun) -> None:
        kinds = run.evaluators or ["basic_checks", "agent_judge"]
        run.scores = [
            {"evaluator": {"kind": kind, "version": 1}, "status": "pending", "overall": None, "criteria": {}, "evidence": []}
            for kind in kinds
        ]

    def _settle(self, run: FakeRun) -> None:
        for score in run.scores:
            if score["evaluator"]["kind"] == "basic_checks":
                handed_in = run.ended_reason is None
                score.update(
                    status="done",
                    overall=0.5 if handed_in else 0.0,
                    checks=[
                        {"id": "finished", "label": "Handed in, not stopped or cut off", "passed": handed_in},
                        {"id": "deliverable:handover", "label": "Handover handed in", "passed": False},
                    ],
                )
            elif self.judge_fails:
                score.update(status="failed", error="model refused")
            else:
                score.update(
                    status="done",
                    overall=0.7,
                    criteria={"tone": 0.75, "accuracy": 0.625},
                    evidence=[{"criterionId": "tone", "quote": "Thanks for waiting", "where": "chat"}],
                    evaluator={"kind": "agent_judge", "version": 1, "judgeModel": "provider/judge-model"},
                )

    # -- the API --------------------------------------------------------------

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            status, answer = self.handle(request.method, request.url.path, request.headers.get("Authorization", ""), body)
            return httpx.Response(status, json=answer)

        return httpx.MockTransport(handle)

    def handle(self, method: str, path: str, auth: str, body: Any) -> tuple[int, dict[str, Any]]:
        with self._lock:
            return self._handle(method, path, auth, body)

    def _handle(self, method: str, path: str, auth: str, body: Any) -> tuple[int, dict[str, Any]]:
        self.seen_keys.add(auth.removeprefix("Bearer "))
        path = path.removeprefix(PREFIX)
        self.calls.append((method, path, body))
        if auth != f"Bearer {KEY}":
            return 401, {"error": "A valid API key is required: Authorization: Bearer <key>"}
        if method == "GET" and path == "/episodes":
            return 200, {
                "episodes": [
                    {
                        "id": EPISODE,
                        **({"slug": SLUG} if self.slugs else {}),
                        "name": "First hour at the helpdesk",
                        "version": self.launched_version,
                        "minutes": 20,
                        "goal": {
                            "headline": "Clear the morning queue",
                            "facts": ["It is your first day", "Dana wants a handover by 10:30"],
                        },
                        "criteria": [
                            {"id": "tone", "title": "Tone", "weight": 1},
                            {"id": "accuracy", "title": "Accuracy", "weight": 1},
                        ],
                        "evaluators": [{"kind": "basic_checks"}, {"kind": "agent_judge"}],
                    }
                ]
            }
        if method == "POST" and path == "/runs":
            if body.get("episode") not in ((EPISODE, SLUG) if self.slugs else (EPISODE,)):
                return 400, {"error": "No launched episode with that id"}
            if body.get("version") is not None and body["version"] != self.launched_version:
                return 400, {"error": f"This episode's launched version is {self.launched_version}, not {body['version']}"}
            if sum(r.state in ("issued", "running") for r in self.runs.values()) >= self.open_limit:
                return 400, {"error": f"This key has {self.open_limit} runs open. Finish or abandon one first."}
            new = FakeRun(id=f"run_{len(self.runs) + 1}", label=body.get("label", "Agent"), evaluators=body.get("evaluators"))
            self.runs[new.id] = new
            return 201, {"runId": new.id, "url": f"{self.link_base}/run/tok_{new.id}", "expiresAt": 1_900_000_000_000}
        parts = path.split("/")  # ["", "runs", id, rest?]
        run = self.runs.get(parts[2]) if len(parts) > 2 and parts[1] == "runs" else None
        if run is None:
            return 404, {"error": "No run with that id"}
        rest = parts[3] if len(parts) > 3 else ""
        if self.flaky_run_calls > 0:
            self.flaky_run_calls -= 1
            return 502, {"error": "The environment API could not be reached"}
        if method == "GET" and rest == "":
            return 200, {
                "runId": run.id,
                "episode": EPISODE,
                "version": self.launched_version,
                "label": run.label,
                "state": run.state,
                **({"endedReason": run.ended_reason} if run.ended_reason else {}),
            }
        if method == "GET" and rest == "score":
            if run.state == "finished" and any(s["status"] == "pending" for s in run.scores) and not self.never_scores:
                if self.score_polls_until_done <= 0:
                    self._settle(run)
                else:
                    self.score_polls_until_done -= 1
            pending = [s["evaluator"]["kind"] for s in run.scores if s["status"] == "pending"]
            scorers = [s for s in run.scores if s["evaluator"]["kind"] != "basic_checks"] or run.scores
            done = [s for s in scorers if s["status"] == "done"]
            overall = None if pending or not done else sum(s["overall"] for s in done) / len(done)
            return 200, {"runId": run.id, "state": run.state, "overall": overall, "pending": pending, "evaluators": run.scores}
        if method == "POST" and rest == "abandon":
            if run.state == "issued":
                run.state = "expired"
            elif run.state == "running":
                run.state, run.ended_reason = "finished", "abandoned"
                self._queue_scores(run)
            return 200, {"runId": run.id, "state": run.state}
        return 404, {"error": "Not found"}

    # -- over HTTP ------------------------------------------------------------

    def serve(self, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
        """Serves the API and the run links on a thread; `server.shutdown()` stops it."""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
                pass

            def _answer(self, status: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _route(self, method: str) -> None:
                parts = urlsplit(self.path)
                if parts.path.startswith("/run/tok_"):
                    run_id = parts.path.removeprefix("/run/tok_")
                    with fake._lock:
                        if run_id not in fake.runs:
                            self._answer(404, {"error": "No such link"})
                            return
                        fake.open(run_id)
                        if "1" in parse_qs(parts.query).get("handin", []):
                            fake.hand_in(run_id)
                        state = fake.runs[run_id].state
                    self._answer(200, {"page": "episode", "state": state})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                status, answer = fake.handle(method, parts.path, self.headers.get("Authorization", ""), body)
                self._answer(status, answer)

            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                self._route("GET")

            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                self._route("POST")

        server = ThreadingHTTPServer((host, port), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
