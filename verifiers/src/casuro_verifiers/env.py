"""The single-agent env for Casuro episodes, with the defaults an episode needs.

- The agent's default harness is `browser-use`, which drives a real Chromium.
- Its default runtime is local Docker with Microsoft's Playwright image, which
  carries Chromium. Both can be overridden (`--env.agent.harness.id`,
  `--env.agent.runtime.*`).
- After the agent is done, whatever happened to it, any run its episode
  opened and did not close is abandoned (see `runs`).
"""

from __future__ import annotations

import asyncio

import verifiers.v1 as vf

from casuro_verifiers import runs

#: Microsoft's Playwright for Python image (Ubuntu 24.04, Chromium), pinned by digest.
BROWSER_IMAGE = (
    "mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0"
)


class CasuroEnvConfig(vf.EnvConfig):
    agent: vf.AgentConfig = vf.AgentConfig(
        harness={"id": "browser-use"},
        runtime={"type": "docker", "image": BROWSER_IMAGE},
    )


class CasuroEnv(vf.Env[CasuroEnvConfig]):
    async def run(self, task: vf.Task, agents: vf.Agents) -> None:
        opened: list[str] = []
        token = runs.episode_runs.set(opened)
        try:
            await agents.agent.run(task)
        finally:
            runs.episode_runs.reset(token)
            # Shielded: a cancelled episode still ends the run it opened.
            await asyncio.shield(runs.abandon(opened))
