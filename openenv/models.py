"""The action, observation and state of a Casuro episode environment."""

from typing import Literal

from pydantic import Field

from openenv.core.env_server.types import Action, Observation, State


class EpisodeAction(Action):
    """What a trainer can do once its agent has had the link.

    `finish`: the agent is done. Waits for the run to be handed in (a few
    seconds' grace), ends it where it stands if it was not, then waits for
    its score. Call it again while the observation's state is `scoring`.

    `abandon`: the agent failed. Ends the run now; a run under way is still
    scored on what it did.
    """

    command: Literal["finish", "abandon"] = Field(default="finish", description="finish or abandon")


class EpisodeObservation(Observation):
    """A run of one episode: the link and goal at reset, the score when done.

    The score is `reward` (0 to 1). The score of each criterion, each
    evaluator's own result and the episode's version are in `metadata`.
    """

    run_id: str = Field(default="", description="The run on Casuro")
    url: str = Field(default="", description="The link the agent opens in its own browser")
    goal: str = Field(default="", description="What the episode asks of the agent, as its first screen says it")
    episode: str = Field(default="", description="The episode as pinned: its id or its public slug")
    episode_name: str = Field(default="", description="The episode's name")
    version: str = Field(default="", description="The episode's version (the hash of its build)")
    minutes: int = Field(default=0, description="How long the agent has once it opens the link")
    expires_at: int | None = Field(default=None, description="When an unopened link stops working (ms since epoch)")
    state: str = Field(
        default="",
        description="issued, running, scoring, scored, or ended (no score)",
    )


class EpisodeState(State):
    run_id: str | None = Field(default=None, description="The open run, if any")
    episode: str | None = Field(default=None, description="Its episode as pinned: its id or its public slug")
    version: str | None = Field(default=None, description="Its episode's version")
    phase: str = Field(default="idle", description="idle, open, scoring or done")
