"""The OpenEnv server for Casuro episodes.

Run it where the API key can live (never on a public Space):

    CASURO_API_KEY=... CASURO_EPISODES=<episode id or slug>[@<version>] \
        uvicorn server.app:app --host 127.0.0.1 --port 8000

or, installed, `casuro-openenv-server --port 8000`. The API is
https://app.casuro.ai/api/env/v1; CASURO_API_URL overrides it.

A run lasts across calls, so it is reached over the WebSocket (`EnvClient`,
`/ws`). The stateless HTTP `/reset` and `/step` would start a run and end it
in the same request; they answer 409 instead.
"""

import os

from fastapi import Request
from fastapi.responses import JSONResponse

try:
    from openenv.core.env_server.http_server import create_app
except Exception as error:  # pragma: no cover
    raise ImportError("openenv is required: pip install openenv") from error

try:
    from ..models import EpisodeAction, EpisodeObservation, EpisodeState
    from .episode_environment import ENV_NAME, CasuroEpisodeEnvironment
except ImportError:
    from models import EpisodeAction, EpisodeObservation, EpisodeState  # type: ignore[no-redef]
    from server.episode_environment import ENV_NAME, CasuroEpisodeEnvironment  # type: ignore[no-redef]

# Casuro lets one key hold 5 runs open at once; one session holds one run.
MAX_SESSIONS = int(os.environ.get("CASURO_MAX_SESSIONS", "5"))

app = create_app(
    CasuroEpisodeEnvironment,
    EpisodeAction,
    EpisodeObservation,
    env_name=ENV_NAME,
    max_concurrent_envs=MAX_SESSIONS,
    state_cls=EpisodeState,
)

STATELESS = {"/reset", "/step"}


@app.middleware("http")
async def runs_need_a_session(request: Request, call_next):
    if request.method == "POST" and request.url.path in STATELESS:
        return JSONResponse(
            status_code=409,
            content={
                "error": "A run lasts across calls: connect over the WebSocket (/ws) with EnvClient "
                "and call reset and step there."
            },
        )
    return await call_next(request)


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
