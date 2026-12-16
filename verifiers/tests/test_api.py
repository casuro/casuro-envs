from __future__ import annotations

import asyncio

import httpx
import pytest

from casuro_verifiers.api import CasuroApi, CasuroApiError, Settings, _answer, list_episodes
from fake_casuro import EPISODE, KEY, VERSION, FakeCasuro, FakeServer


def test_settings_come_from_the_environment_and_hide_the_key(served: FakeServer) -> None:
    settings = Settings.from_env()
    assert settings.api_url == served.url + "/api/env/v1"
    assert KEY not in repr(settings)


def test_settings_refuse_a_missing_key(served: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CASURO_API_KEY")
    with pytest.raises(ValueError, match="CASURO_API_KEY"):
        Settings.from_env()


def test_the_api_address_defaults_to_casuro(served: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CASURO_API_URL")
    assert Settings.from_env().api_url == "https://app.casuro.ai/api/env/v1"


def test_the_full_api_address_works_too(served: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CASURO_API_URL", served.url + "/api/env/v1/")
    [episode] = list_episodes(Settings.from_env())
    assert episode.id == EPISODE


def test_episodes_carry_the_goal_and_the_version(served: FakeServer) -> None:
    [episode] = list_episodes(Settings.from_env())
    # Casuro's API lists no slug yet.
    assert (episode.id, episode.slug, episode.version, episode.minutes) == (EPISODE, None, VERSION, 20)
    assert episode.headline == "Clear the refund queue"
    assert [c["id"] for c in episode.criteria] == ["tone", "accuracy"]


def test_a_refusal_says_why_and_never_names_the_key(served: FakeServer) -> None:
    with pytest.raises(CasuroApiError) as refused:
        list_episodes(Settings(served.url, "csr_wrong_key"))
    assert refused.value.status == 401
    assert "API key is required" in refused.value.message
    # It names the setting that holds the key and where a key is made.
    assert "check CASURO_API_KEY" in refused.value.message
    assert "Settings > API keys" in refused.value.message
    assert "csr_wrong_key" not in str(refused.value)


def test_an_address_that_is_not_the_api_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    # A web page's 404, as https://app.casuro.ai answers a path outside the API.
    page = httpx.Response(404, headers={"content-type": "text/html"}, text="<html>Not found</html>")
    with pytest.raises(CasuroApiError, match="check CASURO_API_URL") as refused:
        _answer(page)
    assert refused.value.status == 404


def test_an_unreachable_api_names_the_path_not_the_key() -> None:
    async def call() -> None:
        async with CasuroApi(Settings("http://127.0.0.1:9", KEY)) as api:
            await api.episodes()

    with pytest.raises(CasuroApiError) as failed:
        asyncio.run(call())
    assert failed.value.status == 0
    assert "/episodes" in failed.value.message
    assert KEY not in str(failed.value)


def test_the_five_requests(fake: FakeCasuro) -> None:
    async def call() -> None:
        async with CasuroApi(Settings.from_env()) as api:
            started = await api.start_run(EPISODE, VERSION, "label", ["basic_checks"])
            run_id = started["runId"]
            assert (await api.run(run_id))["state"] == "issued"
            assert (await api.abandon(run_id))["state"] == "expired"
            assert (await api.score(run_id))["state"] == "expired"

    asyncio.run(call())
    body = {"episode": EPISODE, "version": VERSION, "label": "label", "evaluators": ["basic_checks"]}
    assert fake.calls[0] == ("POST", "/runs", body)
