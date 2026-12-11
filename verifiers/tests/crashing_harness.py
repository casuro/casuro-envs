"""A harness that fails as soon as it starts, for the framework tests."""

from verifiers.v1.configs.harness import HarnessConfig
from verifiers.v1.harness import Harness
from verifiers.v1.runtimes import ProgramResult


class CrashingHarnessConfig(HarnessConfig):
    pass


class CrashingHarness(Harness[CrashingHarnessConfig]):
    EXECUTES_CODE = False
    NEEDS_CONTAINER = False

    async def launch(self, ctx, trace, runtime, endpoint, secret, mcp_urls, data) -> ProgramResult:
        return ProgramResult(1, "", "the agent crashed")


__all__ = ["CrashingHarness"]
