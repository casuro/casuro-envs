import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

# Import the package as the server does when it runs from its own folder (uvicorn server.app:app).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import episode_environment  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_server() -> Iterator[None]:
    """Each test is a server just started: no episode's version resolved yet."""
    episode_environment._resolved.clear()
    yield
    episode_environment._resolved.clear()
