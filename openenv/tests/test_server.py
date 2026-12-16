"""The server as a trainer reaches it: OpenEnv's own app, over its WebSocket."""

import importlib.util
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server.episode_environment as episode_environment
from fake_casuro import EPISODE, KEY, SLUG, VERSION, FakeCasuro

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fake(monkeypatch):
    fake = FakeCasuro()
    real = episode_environment.CasuroApi

    class Faked(real):  # type: ignore[misc, valid-type]
        def __init__(self, base_url, api_key, **kwargs):
            super().__init__(base_url, api_key, transport=fake.transport())

    monkeypatch.setattr(episode_environment, "CasuroApi", Faked)
    monkeypatch.setenv("CASURO_API_URL", "https://api.example")
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    monkeypatch.setenv("CASURO_EPISODES", f"{EPISODE}@{VERSION}")
    return fake


@pytest.fixture
def client(fake):
    from server.app import app

    with TestClient(app) as client:
        yield client


def test_a_run_over_the_websocket_from_reset_to_score(client, fake):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "reset", "data": {"seed": 0}})
        opened = ws.receive_json()
        assert opened["type"] == "observation"
        observation = opened["data"]["observation"]
        assert observation["url"].startswith("https://app.example/run/")
        assert opened["data"]["done"] is False
        assert KEY not in str(opened)

        fake.open_and_hand_in(observation["run_id"])
        ws.send_json({"type": "step", "data": {"command": "finish"}})
        scored = ws.receive_json()["data"]
        assert scored["done"] is True and scored["reward"] == 0.7
        assert scored["metadata"]["criteria"] == {"tone": 0.75, "accuracy": 0.625}
        assert scored["metadata"]["version"] == VERSION

        ws.send_json({"type": "state"})
        state = ws.receive_json()["data"]
        assert state["phase"] == "done" and state["run_id"] == observation["run_id"]


def test_a_slug_pinned_without_a_version_runs_at_the_current_version(client, fake, monkeypatch):
    monkeypatch.setenv("CASURO_EPISODES", SLUG)
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "reset", "data": {}})
        observation = ws.receive_json()["data"]["observation"]
        assert (observation["episode"], observation["version"]) == (EPISODE, VERSION)
    assert ("POST", "/runs", {"episode": EPISODE, "version": VERSION, "label": "OpenEnv"}) in fake.calls


def test_a_dropped_session_abandons_its_run(client, fake):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "reset", "data": {}})
        run_id = ws.receive_json()["data"]["observation"]["run_id"]
        fake.open(run_id)
    # The agent crashed and the trainer went away: the run is ended, not left open.
    # The server closes the session after the socket drops, on its own thread, so wait for it.
    deadline = time.monotonic() + 5
    while fake.runs[run_id].ended_reason is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert fake.runs[run_id].ended_reason == "abandoned"


def test_the_stateless_http_calls_point_to_the_websocket(client, fake):
    for path in ("/reset", "/step"):
        response = client.post(path, json={})
        assert response.status_code == 409
        assert "WebSocket" in response.json()["error"]
    assert fake.runs == {}
    # The rest of the contract answers as OpenEnv's does.
    assert client.get("/health").status_code == 200
    assert client.get("/metadata").json()["name"] == "casuro_episodes"
    schema = client.get("/schema").json()
    assert schema["action"]["properties"]["command"]["enum"] == ["finish", "abandon"]
    assert "/reset" in client.get("/openapi.json").json()["paths"]


def test_the_client_reads_a_result_back_into_typed_models():
    spec = importlib.util.spec_from_file_location("casuro_episodes", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    package = importlib.util.module_from_spec(spec)
    sys.modules["casuro_episodes"] = package
    spec.loader.exec_module(package)
    env = package.CasuroEpisodeEnv(base_url="http://localhost:8000")
    result = env._parse_result(
        {
            "observation": {"run_id": "run_1", "url": "u", "state": "scored", "metadata": {}},
            "reward": 0.7,
            "done": True,
            "metadata": {"criteria": {"tone": 0.75}},
        }
    )
    assert result.reward == 0.7 and result.done
    assert result.observation.metadata["criteria"] == {"tone": 0.75}
    assert env._step_payload(package.EpisodeAction(command="abandon")) == {"command": "abandon"}
    assert env._parse_state({"episode_id": "e", "step_count": 1, "phase": "open"}).phase == "open"
