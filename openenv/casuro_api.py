"""A small client for Casuro's environment API (/api/env/v1).

Every request carries the organization's API key. The key stays in this
object: it is never logged, never put in an exception message, and never
returned to whoever calls the environment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

API_PREFIX = "/api/env/v1"
#: Where Casuro serves the environment API. CASURO_API_URL overrides it.
DEFAULT_API_URL = "https://app.casuro.ai" + API_PREFIX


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
    #: The build a run started now takes: the launched one, or the one a licence pins.
    version: str
    minutes: int
    headline: str | None
    facts: list[str]
    criteria: list[dict[str, Any]]
    evaluators: list[dict[str, Any]]
    #: The episode's public slug, once the API lists it.
    slug: str | None = None

    def is_named(self, episode: str) -> bool:
        """Whether `episode` names this episode: its id, or its public slug."""
        return episode in (self.id, self.slug)


def find_episode(episodes: list[Episode], episode: str) -> Episode | None:
    """The listed episode `episode` names, by id or by public slug."""
    return next((e for e in episodes if e.is_named(episode)), None)


class CasuroApi:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if not api_key:
            raise ValueError("The Casuro API key is not set (CASURO_API_KEY)")
        self._http = httpx.Client(
            base_url=api_address(base_url),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
            transport=transport,
        )

    def __repr__(self) -> str:
        return f"CasuroApi({self._http.base_url})"

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self._http.request(method, path, json=body)
        except httpx.HTTPError as error:
            # The transport's own message, never the request's headers.
            raise CasuroApiError(0, f"{type(error).__name__} reaching {path}") from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code >= 400 or not isinstance(data, dict):
            message = data.get("error") if isinstance(data, dict) else None
            raise CasuroApiError(response.status_code, str(message or response.reason_phrase))
        return data

    def episodes(self) -> list[Episode]:
        listed = self._call("GET", "/episodes").get("episodes", [])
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

    def start_run(
        self,
        episode: str,
        version: str | None,
        label: str,
        evaluators: list[str] | None = None,
    ) -> dict[str, Any]:
        """Starts a run of `episode` (its id or public slug, sent as given). With `version`, the
        API refuses rather than start a run of another build."""
        body: dict[str, Any] = {"episode": episode, "label": label}
        if version is not None:
            body["version"] = version
        if evaluators is not None:
            body["evaluators"] = evaluators
        return self._call("POST", "/runs", body)

    def run(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/runs/{run_id}")

    def score(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/runs/{run_id}/score")

    def abandon(self, run_id: str) -> dict[str, Any]:
        return self._call("POST", f"/runs/{run_id}/abandon")
