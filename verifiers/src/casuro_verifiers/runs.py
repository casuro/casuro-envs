"""Keeps track of the Casuro runs this process opened, so none is left open.

verifiers skips `Task.finalize` when a rollout fails (the harness crashed, a
stage timed out, the rollout was cancelled), so the task cannot be the only
one to end its run. Three things do:

- `Task.finalize` ends the run in the normal case and marks it closed here.
- `CasuroEnv.run` gathers the runs its episode opened (through a context
  variable, which the rollout's tasks inherit) and abandons any still open
  once the agent is done, whatever happened to it. A retried attempt's
  setup also abandons the previous attempt's run.
- At process exit, every run still open is abandoned.

A run abandoned before its link was opened is never scored; one abandoned
while running is scored on what the agent did.
"""

from __future__ import annotations

import atexit
import contextvars

from verifiers.v1.utils.logging import get_logger

from casuro_verifiers.api import CasuroApi, CasuroApiError, Settings, abandon_now

# Under verifiers' logger, so these lines show in the run's own output.
log = get_logger("verifiers.v1.casuro")

#: Every run this process opened and has not closed, with the settings that opened it.
_open: dict[str, Settings] = {}

#: The run ids opened for the episode being played, when `CasuroEnv` plays it.
episode_runs: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("casuro_episode_runs", default=None)


def opened(run_id: str, settings: Settings) -> None:
    _open[run_id] = settings
    runs = episode_runs.get()
    if runs is not None:
        runs.append(run_id)


def closed(run_id: str) -> None:
    _open.pop(run_id, None)


def is_open(run_id: str) -> bool:
    return run_id in _open


async def abandon(run_ids: list[str]) -> None:
    """Abandons each run still open; a failure is logged, never raised."""
    for run_id in run_ids:
        settings = _open.get(run_id)
        if settings is None:
            continue
        try:
            async with CasuroApi(settings) as api:
                await api.abandon(run_id)
        except CasuroApiError as error:
            log.warning("Could not end Casuro run %s: %s", run_id, error.message)
            continue
        closed(run_id)
        log.info("Ended Casuro run %s, left open by its rollout", run_id)


@atexit.register
def _abandon_at_exit() -> None:
    for run_id, settings in list(_open.items()):
        try:
            abandon_now(settings, run_id)
        except CasuroApiError as error:
            log.warning("Could not end Casuro run %s: %s", run_id, error.message)
        _open.pop(run_id, None)
