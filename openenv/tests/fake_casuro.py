"""A fake of Casuro's environment API, enough to drive the environment in tests."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

KEY = "csr_test_secret_key_0123456789"
EPISODE = "ep_refunds"
#: The episode's public slug, which the API lists and takes in place of its id.
SLUG = "refund-day"
VERSION = "hash-1"


@dataclass
class FakeRun:
    id: str
    state: str = "issued"  # issued, running, finished, expired
    ended_reason: str | None = None
    evaluators: list[dict[str, Any]] = field(default_factory=list)


class FakeCasuro:
    def __init__(self, launched_version: str = VERSION):
        self.launched_version = launched_version
        #: The episode's public slug now: renaming the episode changes it.
        self.slug = SLUG
        self.runs: dict[str, FakeRun] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.seen_keys: set[str] = set()
        # What happens on each GET /runs/{id}/score while the run is being scored.
        self.score_polls_until_done = 0
        self.judge_fails = False

    # -- what the test does to a run, as the agent and the scorers would ----

    def open_and_hand_in(self, run_id: str) -> None:
        run = self.runs[run_id]
        run.state = "finished"
        self._queue_scores(run)

    def open(self, run_id: str) -> None:
        self.runs[run_id].state = "running"

    def _queue_scores(self, run: FakeRun) -> None:
        run.evaluators = [
            {
                "evaluator": {"kind": "basic_checks", "version": 1},
                "status": "pending",
                "overall": None,
                "criteria": {},
                "evidence": [],
            },
            {
                "evaluator": {"kind": "agent_judge", "version": 1},
                "status": "pending",
                "overall": None,
                "criteria": {},
                "evidence": [],
            },
        ]

    def _settle(self, run: FakeRun) -> None:
        checks, judge = run.evaluators
        checks.update(status="done", overall=0.5 if run.ended_reason else 1.0, checks=[])
        if self.judge_fails:
            judge.update(status="failed", error="model refused")
        else:
            judge.update(
                status="done",
                overall=0.7,
                criteria={"tone": 0.75, "accuracy": 0.625},
                evaluator={"kind": "agent_judge", "version": 1, "judgeModel": "openai/gpt-5.6-sol"},
            )

    # -- the API ------------------------------------------------------------

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        self.seen_keys.add(auth.removeprefix("Bearer "))
        path = request.url.path.removeprefix("/api/env/v1")
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if auth != f"Bearer {KEY}":
            return httpx.Response(401, json={"error": "A valid API key is required"})
        if request.method == "GET" and path == "/episodes":
            return httpx.Response(
                200,
                json={
                    "episodes": [
                        {
                            "id": EPISODE,
                            "slug": self.slug,
                            "name": "Refund day",
                            "version": self.launched_version,
                            "minutes": 20,
                            "goal": {"headline": "Clear the refund queue", "facts": ["You run support today"]},
                            "criteria": [
                                {"id": "tone", "title": "Tone", "weight": 1},
                                {"id": "accuracy", "title": "Accuracy", "weight": 1},
                            ],
                            "evaluators": [{"kind": "basic_checks"}, {"kind": "agent_judge"}],
                        }
                    ]
                },
            )
        if request.method == "POST" and path == "/runs":
            if body.get("episode") not in (EPISODE, self.slug):
                return httpx.Response(400, json={"error": "No launched episode with that id"})
            if "version" in body and body["version"] != self.launched_version:
                return httpx.Response(
                    400, json={"error": f"This episode's launched version is {self.launched_version}, not {body.get('version')}"}
                )
            run = FakeRun(id=f"run_{len(self.runs) + 1}")
            self.runs[run.id] = run
            return httpx.Response(
                201, json={"runId": run.id, "url": f"https://app.example/run/tok_{run.id}", "expiresAt": 1_900_000_000_000}
            )
        parts = path.split("/")  # ["", "runs", id, rest?]
        run = self.runs.get(parts[2]) if len(parts) > 2 else None
        if run is None:
            return httpx.Response(404, json={"error": "No run with that id"})
        rest = parts[3] if len(parts) > 3 else ""
        if request.method == "GET" and rest == "":
            return httpx.Response(
                200,
                json={
                    "runId": run.id,
                    "episode": EPISODE,
                    "version": self.launched_version,
                    "state": run.state,
                    **({"endedReason": run.ended_reason} if run.ended_reason else {}),
                },
            )
        if request.method == "GET" and rest == "score":
            if run.state == "finished" and any(e["status"] == "pending" for e in run.evaluators):
                if self.score_polls_until_done <= 0:
                    self._settle(run)
                else:
                    self.score_polls_until_done -= 1
            pending = [e["evaluator"]["kind"] for e in run.evaluators if e["status"] == "pending"]
            scorers = [e for e in run.evaluators if e["evaluator"]["kind"] != "basic_checks"]
            done = [e for e in scorers if e["status"] == "done"]
            overall = None if pending or not done else sum(e["overall"] for e in done) / len(done)
            return httpx.Response(
                200,
                json={"runId": run.id, "state": run.state, "overall": overall, "pending": pending, "evaluators": run.evaluators},
            )
        if request.method == "POST" and rest == "abandon":
            if run.state == "issued":
                run.state = "expired"
            elif run.state == "running":
                run.state, run.ended_reason = "finished", "abandoned"
                self._queue_scores(run)
            return httpx.Response(200, json={"runId": run.id, "state": run.state})
        return httpx.Response(404, json={"error": "Not found"})


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
