"""The single-agent env for Casuro episodes, with the defaults an episode needs.

- The agent's default harness is `browser-use`, which drives a real Chromium.
- Its default runtime is local Docker with Microsoft's Playwright image, which
  carries Chromium. Both can be overridden (`--env.agent.harness.id`,
  `--env.agent.runtime.*`).
- After the agent is done, whatever happened to it, any run its episode
  opened and did not close is abandoned (see `runs`).
- A Casuro key may hold 5 runs open at once, and `vf-run` plays 128 episodes
  at once by default. So the env plays at most `max_open_runs` (5) episodes
  at a time in this process; the others wait their turn before their agent
  and its container start.
"""

from __future__ import annotations

import asyncio
import weakref

import verifiers.v1 as vf
from pydantic import Field

from casuro_verifiers import runs

#: Microsoft's Playwright for Python image (Ubuntu 24.04, Chromium), pinned by digest.
BROWSER_IMAGE = (
    "mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0"
)


#: Casuro's limit of runs one key may hold open at once.
OPEN_RUN_LIMIT = 5


class CasuroEnvConfig(vf.EnvConfig):
    agent: vf.AgentConfig = vf.AgentConfig(
        harness={"id": "browser-use"},
        runtime={"type": "docker", "image": BROWSER_IMAGE},
    )
    max_open_runs: int | None = Field(OPEN_RUN_LIMIT, ge=1)
    """Episodes this process plays at once, each holding one Casuro run open (None: no limit).
    Lower it when several processes share one key: the limit of 5 is the key's."""


#: One gate per event loop, shared by every env of the process: the limit is the key's.
_gates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()


def _gate(limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    gate = _gates.get(loop)
    if gate is None:
        gate = _gates[loop] = asyncio.Semaphore(limit)
    return gate


class CasuroEnv(vf.Env[CasuroEnvConfig]):
    async def run(self, task: vf.Task, agents: vf.Agents) -> None:
        limit = self.config.max_open_runs
        if limit is None:
            await self._play(task, agents)
            return
        async with _gate(limit):
            await self._play(task, agents)

    async def _play(self, task: vf.Task, agents: vf.Agents) -> None:
        opened: list[str] = []
        token = runs.episode_runs.set(opened)
        try:
            await agents.agent.run(task)
        finally:
            runs.episode_runs.reset(token)
            # Shielded: a cancelled episode still ends the run it opened.
            await asyncio.shield(runs.abandon(opened))
