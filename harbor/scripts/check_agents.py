"""Model-free agents for checking a task against the fake API (scripts/fake_trial.py).

They act from inside the agent's container exactly as a browser would: they
open http://casuro:8080/, follow its redirect to the run link and fetch it.
The fake API treats fetching a link as opening the run and `?handin=1` as
handing it in. Against the real Casuro they would only open the run.
"""

from __future__ import annotations

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

OPEN_LINK = "curl -fsS -o /dev/null -w '%{redirect_url}' http://casuro:8080/"


class _Player(BaseAgent):
    hand_in = True

    def version(self) -> str:
        return "1.0.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        found = await environment.exec(OPEN_LINK, timeout_sec=60)
        link = (found.stdout or "").strip()
        if found.return_code != 0 or not link:
            raise RuntimeError(f"No run link from the sidecar: {found.stdout} {found.stderr}")
        page = await environment.exec(f"curl -fsS '{link}{'?handin=1' if self.hand_in else ''}'", timeout_sec=60)
        if page.return_code != 0:
            raise RuntimeError(f"Could not open the run link: {page.stdout} {page.stderr}")


class HandInPlayer(_Player):
    """Opens the run and hands it in."""

    @staticmethod
    def name() -> str:
        return "casuro-check-hand-in"


class WalkAwayPlayer(_Player):
    """Opens the run and stops without handing in: the collect hook must end it."""

    hand_in = False

    @staticmethod
    def name() -> str:
        return "casuro-check-walk-away"
