"""A Harbor agent that hands the episode to a person.

For a live check of the task without a model: in place of an agent driving
a browser, it asks the sidecar for the run's link from inside the agent's
container, prints the link and the goal, and waits until the person has
handed in on the page (or the run has ended). Then Harbor goes on as with
any agent: the collect hook ends the run, the verifier writes reward.json.

    harbor run -p <task> --agent person_agent:PersonAgent   (with scripts/ on PYTHONPATH)

`--ak app_url=<address>` prints the link on another address of the Casuro app
address, for a deployment whose links name a host that is not up.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from harbor.agents.base import BaseAgent
from harbor.agents.options import AgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from pydantic import Field

SIDECAR = "http://casuro:8080"
ENDED = ("finished", "expired")


class PersonAgentOptions(AgentOptions):
    app_url: str | None = Field(default=None, description="Print the run link on this app address instead.")
    poll_s: float = Field(default=5.0, description="Seconds between looks at the run's state.")


def relink(url: str, app_url: str | None) -> str:
    """The same run link on another app address: the path and token stay."""
    if not app_url:
        return url
    link, app = urlsplit(url), urlsplit(app_url)
    return urlunsplit((app.scheme, app.netloc, link.path, link.query, link.fragment))


class PersonAgent(BaseAgent):
    options_model = PersonAgentOptions

    @staticmethod
    def name() -> str:
        return "casuro-person"

    def version(self) -> str:
        return "1.0.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    async def _run_info(self, environment: BaseEnvironment) -> dict[str, Any]:
        result = await environment.exec(f"curl -fsS --max-time 30 {SIDECAR}/run", timeout_sec=60)
        if result.return_code != 0:
            raise RuntimeError(f"The sidecar did not answer: {(result.stdout or '') + (result.stderr or '')}".strip())
        return json.loads(result.stdout or "{}")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        options = self.options
        assert isinstance(options, PersonAgentOptions)
        run = await self._run_info(environment)
        link = relink(run["url"], options.app_url)
        (self.logs_dir / "run.json").write_text(json.dumps({**run, "link": link}, indent=2))
        print(
            f"\nEpisode   {run['episodeName']} (version {run['version']})\n"
            f"Run       {run['runId']}, {run['minutes']} minutes once opened\n"
            f"Link      {link}\n"
            f"Goal\n{run['goal']}\n\n"
            "Open the link, play the episode and hand it in. This trial goes on once Casuro records the hand-in.\n",
            flush=True,
        )
        state = run.get("state")
        while state not in ENDED:
            await asyncio.sleep(options.poll_s)
            try:
                state = (await self._run_info(environment)).get("state")
            except (RuntimeError, ValueError) as error:
                self.logger.warning("Could not read the run's state: %s", error)
        print(f"Run {run['runId']} is {state}; Harbor ends the agent phase and asks for the score.", flush=True)
