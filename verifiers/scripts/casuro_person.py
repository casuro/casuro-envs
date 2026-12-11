"""A verifiers harness that puts a person in the agent's seat.

For trying an episode end to end without a model: the harness reads the run
file the task wrote into the agent's working directory, exactly as an agent
would, shows it, and waits until the person has played the episode in their
own browser and pressed Enter. It makes no model calls.

verifiers loads a harness by module name, so this folder must be on the
Python path: `scripts/live_run.py` arranges that.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from urllib.parse import urlsplit

from verifiers.v1.clients import ModelContext
from verifiers.v1.configs.harness import HarnessConfig
from verifiers.v1.harness import Harness
from verifiers.v1.runtimes import ProgramResult, Runtime
from verifiers.v1.task import TaskData
from verifiers.v1.trace import Trace

from casuro_verifiers.taskset import RUN_FILE


class PersonHarnessConfig(HarnessConfig):
    pass


class PersonHarness(Harness[PersonHarnessConfig]):
    # Runs in the evaluator's process and executes nothing in the runtime.
    EXECUTES_CODE = False
    NEEDS_CONTAINER = False

    async def launch(
        self,
        ctx: ModelContext,
        trace: Trace,
        runtime: Runtime,
        endpoint: str,
        secret: str,
        mcp_urls: dict[str, str],
        data: TaskData,
    ) -> ProgramResult:
        run_file = (await runtime.read(RUN_FILE)).decode()
        print(f"\n--- {RUN_FILE}, as the agent sees it ---\n{run_file}", flush=True)
        app_url = os.environ.get("CASURO_PERSON_APP_URL", "").rstrip("/")
        link = re.search(r"^Link: (\S+)$", run_file, re.MULTILINE)
        if app_url and link:
            # The same run page on another address of the app (a local one, say).
            parts = urlsplit(link.group(1))
            print(f"Open it at {app_url}{parts.path}{'?' + parts.query if parts.query else ''}\n", flush=True)
        print("Open the link, play the episode and hand in.", flush=True)
        await asyncio.to_thread(_wait_for_enter)
        return ProgramResult(0, "", "")


def _wait_for_enter() -> None:
    print("Press Enter once you have handed in (or to stop here: the run is then ended as it stands)... ", end="", flush=True)
    sys.stdin.readline()


__all__ = ["PersonHarness"]
