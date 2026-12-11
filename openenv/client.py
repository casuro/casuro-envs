"""The client a trainer uses to reach a Casuro episode server."""

from typing import Any, Dict

from openenv.core import EnvClient
from openenv.core.client_types import StepResult

from .models import EpisodeAction, EpisodeObservation, EpisodeState


class CasuroEpisodeEnv(EnvClient[EpisodeAction, EpisodeObservation, EpisodeState]):
    """One session, one run at a time.

    >>> with CasuroEpisodeEnv(base_url="http://localhost:8000").sync() as env:
    ...     opened = env.reset()
    ...     # hand opened.observation.url and .goal to your agent, let it work
    ...     result = env.step(EpisodeAction(command="finish"))
    ...     while not result.done:  # still being scored
    ...         result = env.step(EpisodeAction(command="finish"))
    ...     print(result.reward, result.observation.metadata["criteria"])
    """

    def _step_payload(self, action: EpisodeAction) -> Dict[str, Any]:
        return {"command": action.command}

    def _parse_result(self, payload: Dict[str, Any]) -> StepResult[EpisodeObservation]:
        fields = dict(payload.get("observation", {}))
        fields["metadata"] = payload.get("metadata", fields.get("metadata", {}))
        observation = EpisodeObservation(
            **fields,
            done=payload.get("done", False),
            reward=payload.get("reward"),
        )
        return StepResult(
            observation=observation,
            reward=payload.get("reward"),
            done=payload.get("done", False),
            metadata=payload.get("metadata"),
        )

    def _parse_state(self, payload: Dict[str, Any]) -> EpisodeState:
        return EpisodeState(**payload)
