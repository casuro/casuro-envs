from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from casuro_verifiers import runs  # noqa: E402
from fake_casuro import KEY, FakeCasuro, FakeServer  # noqa: E402


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    server = FakeServer()
    monkeypatch.setenv("CASURO_API_URL", server.url)
    monkeypatch.setenv("CASURO_API_KEY", KEY)
    yield server
    server.close()
    runs._open.clear()


@pytest.fixture
def fake(served: FakeServer) -> FakeCasuro:
    return served.fake
