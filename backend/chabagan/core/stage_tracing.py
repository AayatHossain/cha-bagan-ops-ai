"""A port for the platform's own tracing (statement R13).

The core marks where a pipeline stage starts and ends; an adapter turns each
mark into a span. The default does nothing, so the core runs the same with or
without telemetry.
"""
from contextlib import AbstractContextManager, nullcontext
from typing import Protocol


class StageTracer(Protocol):
    def stage(self, name: str) -> AbstractContextManager: ...


class NoStageTracing:
    def stage(self, name: str) -> AbstractContextManager:
        return nullcontext()


NO_STAGE_TRACING = NoStageTracing()
