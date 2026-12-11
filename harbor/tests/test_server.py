"""The sidecar over HTTP, as the agent's container and Harbor's collect hook reach it."""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from casuro_api import CasuroApi
from fake_casuro import EPISODE, KEY, VERSION, FakeCasuro, FakeClock
from sidecar import Config, Sidecar, make_handler, make_server


@pytest.fixture
def fake() -> FakeCasuro:
    return FakeCasuro()


@pytest.fixture
def sidecar(fake: FakeCasuro, tmp_path: Path) -> Sidecar:
    clock = FakeClock()
    config = Config(
        api_url="https://casuro.example",
        api_key=KEY,
        episode=EPISODE,
        version=VERSION,
        out_dir=tmp_path / "out",
    )
    return Sidecar(config, CasuroApi(config.api_url, config.api_key, transport=fake.transport()), clock=clock, sleep=clock.sleep)


@pytest.fixture
def http(sidecar: Sidecar) -> Iterator[httpx.Client]:
    server = make_server(sidecar, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    with httpx.Client(base_url=f"http://127.0.0.1:{server.server_address[1]}", timeout=10) as client:
        yield client
    server.shutdown()
    server.server_close()


def test_the_address_redirects_to_the_run_link(http: httpx.Client, fake: FakeCasuro) -> None:
    first = http.get("/")
    assert first.status_code == 302
    assert first.headers["location"] == "https://app.example/run/tok_run_1"
    assert http.get("/").headers["location"] == first.headers["location"]
    assert len(fake.runs) == 1


def test_run_describes_the_link_and_the_goal(http: httpx.Client) -> None:
    described = http.get("/run").json()
    assert described["url"] == "https://app.example/run/tok_run_1"
    assert described["goal"].startswith("Clear the morning queue")
    assert described["state"] == "issued"
    assert described["version"] == VERSION


def test_the_reward_waits_for_the_close_and_the_score(http: httpx.Client, fake: FakeCasuro) -> None:
    http.get("/")
    assert http.get("/reward.json").status_code == 409
    fake.hand_in("run_1")
    closed = http.post("/close", params={"wait": "1"})
    assert closed.status_code == 200
    reward = http.get("/reward.json").json()
    assert reward == closed.json()
    assert reward["reward"] == 0.7
    assert all(isinstance(value, float) for value in reward.values())
    details = http.get("/casuro.json").json()
    assert details["runId"] == "run_1"
    assert details["criteria"] == {"tone": 0.75, "accuracy": 0.625}


def test_a_close_without_wait_answers_at_once(http: httpx.Client) -> None:
    assert http.post("/close").status_code == 202
    assert http.get("/reward.json").json() == {"reward": 0.0}


def test_after_the_close_the_link_is_no_longer_handed_out(http: httpx.Client) -> None:
    http.post("/close", params={"wait": "1"})
    refused = http.get("/")
    assert refused.status_code == 409
    assert "agent phase is over" in refused.json()["error"]


def test_a_refusal_from_casuro_is_said_as_it_is(fake: FakeCasuro, http: httpx.Client) -> None:
    fake.launched_version = "hash-2"
    answer = http.get("/")
    assert answer.status_code == 502
    assert "launched version is hash-2" in answer.json()["error"]


def test_a_failed_score_is_an_error_for_the_verifier(fake: FakeCasuro, http: httpx.Client) -> None:
    fake.judge_fails = True
    http.get("/")
    fake.hand_in("run_1")
    assert http.post("/close", params={"wait": "1"}).status_code == 502
    assert http.get("/reward.json").status_code == 502


def test_unknown_paths_are_not_found(http: httpx.Client) -> None:
    assert http.get("/admin").status_code == 404
    assert http.post("/abandon").status_code == 404
    assert http.get("/health").json() == {"ok": True}


class _Connection:
    """A socket stand-in, to send one request from an address other than loopback."""

    def __init__(self, raw: bytes):
        self._in = io.BytesIO(raw)
        self.out = io.BytesIO()

    def makefile(self, mode: str, *args: Any, **kwargs: Any) -> io.BytesIO:
        return self._in if "r" in mode else self.out

    def sendall(self, data: bytes) -> None:
        self.out.write(data)

    def settimeout(self, value: Any) -> None:
        pass

    def setsockopt(self, *args: Any) -> None:
        pass


def test_only_this_container_can_close_the_agent_phase(sidecar: Sidecar) -> None:
    handler = make_handler(sidecar, wait_s=5)
    connection = _Connection(b"POST /close?wait=1 HTTP/1.1\r\nHost: casuro\r\nContent-Length: 0\r\n\r\n")
    handler(connection, ("172.18.0.3", 41000), server=None)  # type: ignore[arg-type]
    status_line = connection.out.getvalue().split(b"\r\n", 1)[0]
    assert b" 403 " in status_line
    assert not sidecar.closed


def test_no_answer_or_file_carries_the_key(http: httpx.Client, fake: FakeCasuro, tmp_path: Path) -> None:
    answers = [http.get("/"), http.get("/run")]
    fake.hand_in("run_1")
    answers += [http.post("/close", params={"wait": "1"}), http.get("/reward.json"), http.get("/casuro.json")]
    fake.launched_version = "other"
    answers += [http.get("/health"), http.get("/nope")]
    for answer in answers:
        assert KEY not in answer.text
        assert KEY not in json.dumps(dict(answer.headers))
    for path in (tmp_path / "out").iterdir():
        assert KEY not in path.read_text()
    assert fake.seen_keys == {KEY}
