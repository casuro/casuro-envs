"""An async client for Casuro's environment API (/api/env/v1).

Async because verifiers runs a worker's rollouts in one event loop: a blocking
request would stall every other rollout. The OpenEnv adapter's client in this
repository makes the same five requests synchronously.

The key stays in this object: it is never logged, never put in an exception
message, and never written anywhere the agent can read.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx

API_PREFIX = "/api/env/v1"
#: Where Casuro serves the environment API. CASURO_API_URL overrides it.
DEFAULT_API_URL = "https://app.casuro.ai" + API_PREFIX

#: Run states, as GET /runs/{id} names them.
OPEN_STATES = ("issued", "running")


def api_address(url: str | None) -> str:
    """The API's full address: `url` (an origin or the full address), or the default when empty."""
    root = (url or "").strip().rstrip("/") or DEFAULT_API_URL
    return root.removesuffix(API_PREFIX) + API_PREFIX


class CasuroApiError(Exception):
    """A request the API refused or could not answer."""

    def __init__(self, status: int, message: str):
        super().__init__(f"Casuro API {status}: {message}")
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Episode:
    id: str
    name: str
    version: str
    minutes: int
    headline: str | None
    facts: list[str]
    criteria: list[dict[str, Any]]
    evaluators: list[dict[str, Any]]
    #: The episode's public slug, if the API lists one. Casuro's API does not list slugs yet
    #: (GET /episodes, envApi.ts), so today an episode is named by its id.
    slug: str | None = None

    def is_named(self, episode: str) -> bool:
        """Whether `episode` names this episode: its id, or its public slug."""
        return episode in (self.id, self.slug)


def find_episode(episodes: list[Episode], episode: str) -> Episode | None:
    """The listed episode `episode` names, by id or by public slug."""
    return next((e for e in episodes if e.is_named(episode)), None)


@dataclass(frozen=True)
class Settings:
    """Where the API is and the key to it, read from the evaluator's environment."""

    api_url: str
    api_key: str

    @classmethod
    def from_env(cls) -> Settings:
        api_url = api_address(os.environ.get("CASURO_API_URL"))
        api_key = os.environ.get("CASURO_API_KEY", "").strip()
        if not api_key:
            raise ValueError("The Casuro API key is not set (CASURO_API_KEY)")
        return cls(api_url, api_key)

    def __repr__(self) -> str:
        return f"Settings(api_url={self.api_url!r}, api_key=<hidden>)"


def _client_options(settings: Settings, timeout_s: float) -> dict[str, Any]:
    return {
        "base_url": api_address(settings.api_url),
        "headers": {"Authorization": f"Bearer {settings.api_key}"},
        "timeout": timeout_s,
    }


#: Said after a 401: which setting holds the key Casuro refused, and where a key is made.
KEY_HINT = "check CASURO_API_KEY: a key is made in Casuro under Settings > API keys"
#: Said when the address answered, but not as Casuro's environment API does.
URL_HINT = "this address is not Casuro's environment API: check CASURO_API_URL"


def _answer(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code >= 400 or not isinstance(data, dict):
        if not isinstance(data, dict):
            # Every answer of the API is a JSON object; anything else came from another server.
            raise CasuroApiError(response.status_code, f"{response.reason_phrase or 'no JSON answer'} ({URL_HINT})")
        message = str(data.get("error") or response.reason_phrase)
        if response.status_code == 401:
            message = f"{message} ({KEY_HINT})"
        raise CasuroApiError(response.status_code, message)
    return data


def parse_episodes(listed: list[dict[str, Any]]) -> list[Episode]:
    found = []
    for row in listed:
        goal = row.get("goal") or {}
        found.append(
            Episode(
                id=row["id"],
                name=row.get("name", ""),
                version=row["version"],
                minutes=int(row.get("minutes") or 0),
                headline=goal.get("headline"),
                facts=list(goal.get("facts") or []),
                criteria=list(row.get("criteria") or []),
                evaluators=list(row.get("evaluators") or []),
                slug=row.get("slug") or None,
            )
        )
    return found


class CasuroApi:
    """One rollout's view of the API. Open it with `async with`."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout_s: float = 30.0,
    ):
        self._http = httpx.AsyncClient(**_client_options(settings, timeout_s))

    def __repr__(self) -> str:
        return f"CasuroApi({self._http.base_url})"

    async def __aenter__(self) -> CasuroApi:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = await self._http.request(method, path, json=body)
        except httpx.HTTPError as error:
            # The transport's own name, never the request's headers.
            raise CasuroApiError(0, f"{type(error).__name__} reaching {path}") from None
        return _answer(response)

    async def episodes(self) -> list[Episode]:
        return parse_episodes((await self._call("GET", "/episodes")).get("episodes", []))

    async def start_run(
        self,
        episode: str,
        version: str,
        label: str,
        evaluators: list[str] | None = None,
    ) -> dict[str, Any]:
        """Starts a run of `episode` (its id: the API takes nothing else) at `version`: the API
        refuses rather than start a run of another build."""
        body: dict[str, Any] = {"episode": episode, "version": version, "label": label}
        if evaluators is not None:
            body["evaluators"] = evaluators
        return await self._call("POST", "/runs", body)

    async def run(self, run_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/runs/{run_id}")

    async def score(self, run_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/runs/{run_id}/score")

    async def abandon(self, run_id: str) -> dict[str, Any]:
        return await self._call("POST", f"/runs/{run_id}/abandon")


def list_episodes(settings: Settings) -> list[Episode]:
    """GET /episodes without an event loop, for `Taskset.load()`."""
    with httpx.Client(**_client_options(settings, 30.0)) as http:
        try:
            response = http.get("/episodes")
        except httpx.HTTPError as error:
            raise CasuroApiError(0, f"{type(error).__name__} reaching /episodes") from None
        return parse_episodes(_answer(response).get("episodes", []))


def abandon_now(settings: Settings, run_id: str) -> None:
    """POST /abandon without an event loop: the last resort when a process exits."""
    with httpx.Client(**_client_options(settings, 10.0)) as http:
        try:
            _answer(http.post(f"/runs/{run_id}/abandon"))
        except httpx.HTTPError as error:
            raise CasuroApiError(0, f"{type(error).__name__} reaching /abandon") from None
