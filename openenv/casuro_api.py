"""A small client for Casuro's environment API (/api/env/v1).

Every request carries the organization's API key. The key stays in this
object: it is never logged, never put in an exception message, and never
returned to whoever calls the environment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import httpx

API_PREFIX = "/api/env/v1"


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
    headline: Optional[str]
    facts: list[str]
    criteria: list[dict[str, Any]]
    evaluators: list[dict[str, Any]]


class CasuroApi:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 30.0,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        if not base_url:
            raise ValueError("The Casuro API address is not set (CASURO_API_URL)")
        if not api_key:
            raise ValueError("The Casuro API key is not set (CASURO_API_KEY)")
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + API_PREFIX,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
            transport=transport,
        )

    def __repr__(self) -> str:
        return f"CasuroApi({self._http.base_url})"

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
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
                )
            )
        return found

    def start_run(
        self,
        episode: str,
        version: str,
        label: str,
        evaluators: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"episode": episode, "version": version, "label": label}
        if evaluators is not None:
            body["evaluators"] = evaluators
        return self._call("POST", "/runs", body)

    def run(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/runs/{run_id}")

    def score(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/runs/{run_id}/score")

    def abandon(self, run_id: str) -> dict[str, Any]:
        return self._call("POST", f"/runs/{run_id}/abandon")
