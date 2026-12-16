"""A fake of Casuro's environment API (/api/env/v1), served on 127.0.0.1.

A real HTTP server, so the package is tested through the same requests it
makes in use, and so verifiers' own commands (vf-validate, vf-run) can be
pointed at it from another process. Its answers follow the platform's
shapes and words (apps/web/convex/simulations/envHttp.ts, envApi.ts,
runScores.ts), not this package's assumptions: GET /episodes lists no slug,
and POST /runs takes an episode's id and nothing else.

Run it alone for a manual check: `python tests/fake_casuro.py` prints the
address and key to export.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

KEY = "csr_test_secret_key_0123456789"
EPISODE = "ep_refunds"
#: The episode's public slug, listed only when a test asks (`lists_slugs`): Casuro's API lists none yet.
SLUG = "refund-day"
VERSION = "hash-1"
OPEN_RUNS = 5


@dataclass
class FakeRun:
    id: str
    label: str
    evaluators_asked: list[str] | None
    #: The build the run took.
    version: str
    state: str = "issued"  # issued, running, finished, expired
    ended_reason: str | None = None
    scores: list[dict[str, Any]] = field(default_factory=list)


class FakeCasuro:
    def __init__(self) -> None:
        self.launched_version = VERSION
        #: The episode's public slug now: renaming the episode changes it.
        self.slug = SLUG
        #: Whether GET /episodes lists the slug, as a later API might. Casuro's does not.
        self.lists_slugs = False
        self.runs: dict[str, FakeRun] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.seen_keys: set[str] = set()
        #: Score polls answered "pending" before the scorers settle.
        self.score_polls_until_done = 0
        self.judge_fails = False
        #: Runs handed in on their own a few run reads after finalize starts looking.
        self.hand_in_after_reads: int | None = None
        self.lock = threading.Lock()

    # -- what a test does to a run, as the agent and the scorers would -----

    def open(self, run_id: str) -> None:
        self.runs[run_id].state = "running"

    def hand_in(self, run_id: str) -> None:
        run = self.runs[run_id]
        run.state = "finished"
        self._queue_scores(run)

    def withdraw(self, run_id: str) -> None:
        """A member of the organization withdraws a run under way in Casuro (entries.ts revoke)."""
        run = self.runs[run_id]
        run.state, run.ended_reason = "expired", "revoked"

    def open_runs(self) -> list[str]:
        return [r.id for r in self.runs.values() if r.state in ("issued", "running")]

    def _queue_scores(self, run: FakeRun) -> None:
        kinds = run.evaluators_asked or ["basic_checks", "agent_judge"]
        run.scores = [
            {"evaluator": {"kind": kind, "version": 1}, "status": "pending", "overall": None, "criteria": {}, "evidence": []}
            for kind in ["basic_checks", *[k for k in kinds if k != "basic_checks"]]
        ]

    def _settle(self, run: FakeRun) -> None:
        for score in run.scores:
            if score["evaluator"]["kind"] == "basic_checks":
                handed_in = run.ended_reason is None
                checks = [
                    {"id": "handed_in", "label": "Handed in", "passed": handed_in},
                    {"id": "reply", "label": "Reply", "passed": True},
                ]
                score.update(status="done", overall=sum(c["passed"] for c in checks) / len(checks), checks=checks)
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

    # -- the API ------------------------------------------------------------

    def handle(self, method: str, path: str, auth: str, body: Any) -> tuple[int, dict[str, Any]]:
        with self.lock:
            return self._handle(method, path, auth, body)

    def _handle(self, method: str, path: str, auth: str, body: Any) -> tuple[int, dict[str, Any]]:
        self.seen_keys.add(auth.removeprefix("Bearer "))
        path = path.removeprefix("/api/env/v1")
        self.calls.append((method, path, body))
        if auth != f"Bearer {KEY}":
            return 401, {"error": "A valid API key is required: Authorization: Bearer <key>"}
        if method == "GET" and path == "/episodes":
            return 200, {
                "episodes": [
                    {
                        "id": EPISODE,
                        **({"slug": self.slug} if self.lists_slugs else {}),
                        "name": "Refund day",
                        "version": self.launched_version,
                        "minutes": 20,
                        "goal": {"headline": "Clear the refund queue", "facts": ["You run support today"]},
                        "criteria": [
                            {"id": "tone", "title": "Tone", "weight": 1},
                            {"id": "accuracy", "title": "Accuracy", "weight": 1},
                        ],
                        "evaluators": [{"kind": "basic_checks", "version": 1}, {"kind": "agent_judge", "version": 1}],
                    }
                ]
            }
        if method == "POST" and path == "/runs":
            if body.get("episode") != EPISODE:
                return 400, {"error": "No launched episode with that id"}
            if "version" in body and body["version"] != self.launched_version:
                return 400, {"error": f"This episode's launched version is {self.launched_version}, not {body.get('version')}"}
            if len(self.open_runs()) >= OPEN_RUNS:
                return 400, {"error": f"This key has {OPEN_RUNS} runs open. Finish or abandon one first."}
            run = FakeRun(
                id=f"run_{len(self.runs) + 1}",
                label=body.get("label", "Agent"),
                evaluators_asked=body.get("evaluators"),
                version=self.launched_version,
            )
            self.runs[run.id] = run
            return 201, {"runId": run.id, "url": f"https://app.example/run/tok_{run.id}", "expiresAt": 1_900_000_000_000}
        parts = path.split("/")  # ["", "runs", id, rest?]
        run = self.runs.get(parts[2]) if len(parts) > 2 and parts[1] == "runs" else None
        if run is None:
            return 404, {"error": "No run with that id"}
        rest = parts[3] if len(parts) > 3 else ""
        if method == "GET" and rest == "":
            if run.state == "running" and self.hand_in_after_reads is not None:
                self.hand_in_after_reads -= 1
                if self.hand_in_after_reads < 0:
                    self.hand_in_after_reads = None
                    run.state = "finished"
                    self._queue_scores(run)
            return 200, {
                "runId": run.id,
                "episode": EPISODE,
                "version": run.version,
                "label": run.label,
                "state": run.state,
                **({"endedReason": run.ended_reason} if run.ended_reason else {}),
            }
        if method == "GET" and rest == "score":
            if run.state == "finished" and any(s["status"] == "pending" for s in run.scores):
                if self.score_polls_until_done <= 0:
                    self._settle(run)
                else:
                    self.score_polls_until_done -= 1
            scorers = [s for s in run.scores if s["evaluator"]["kind"] != "basic_checks"] or run.scores
            done = [s for s in scorers if s["status"] == "done" and s["overall"] is not None]
            waiting = any(s["status"] == "pending" for s in scorers)
            overall = sum(s["overall"] for s in done) / len(done) if done and not waiting else None
            pending = [s["evaluator"]["kind"] for s in run.scores if s["status"] == "pending"]
            return 200, {"runId": run.id, "state": run.state, "overall": overall, "pending": pending, "evaluators": run.scores}
        if method == "POST" and rest == "abandon":
            if run.state == "issued":
                run.state = "expired"
            elif run.state == "running":
                run.state, run.ended_reason = "finished", "abandoned"
                self._queue_scores(run)
            return 200, {"runId": run.id, "state": run.state}
        return 404, {"error": "Not found"}


class FakeServer:
    """Serves a `FakeCasuro` on 127.0.0.1 at a free port until `close()`."""

    def __init__(self, fake: FakeCasuro | None = None):
        self.fake = fake or FakeCasuro()
        fake_ref = self.fake

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                status, answer = fake_ref.handle(self.command, self.path, self.headers.get("Authorization", ""), body)
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _answer
            do_POST = _answer

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    served = FakeServer()
    print(f"export CASURO_API_URL={served.url} CASURO_API_KEY={KEY}")
    print(f"episode: {EPISODE}@{VERSION}")
    try:
        served.thread.join()
    except KeyboardInterrupt:
        served.close()
