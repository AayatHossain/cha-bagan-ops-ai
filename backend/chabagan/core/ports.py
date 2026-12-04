"""Ports: what the domain core needs from the outside world.

The core depends on these interfaces only. Adapters implement them.
"""
from datetime import datetime
from typing import Protocol

from chabagan.core.attribution.reasoning import EvidencePacket, ReasoningResult
from chabagan.core.model import (
    CanaryRoute,
    ConfigRevision,
    Dataset,
    LogLine,
    MetricSeries,
    RemediationAttempt,
    RequestObservation,
    ServiceEntry,
    TraceSpan,
)


class MetricsQuery(Protocol):
    """Read access to stored request telemetry."""

    def list_datasets(self) -> list[Dataset]: ...

    def get_dataset(self, dataset_id: str) -> Dataset | None: ...

    def request_observations(
        self, dataset_id: str, service: str, start: datetime, end: datetime
    ) -> list[RequestObservation]:
        """Requests of one service with start <= timestamp < end."""
        ...

    def request_counts(self, dataset_id: str) -> dict[str, int]:
        """How many request observations are stored for each service."""
        ...

    def metric_series(self, dataset_id: str) -> list[MetricSeries]: ...

    def service_directory(self, dataset_id: str) -> list[ServiceEntry]: ...


class LogQuery(Protocol):
    """Read access to stored log lines."""

    def log_lines(self, dataset_id: str) -> list[LogLine]: ...


class TraceQuery(Protocol):
    """Read access to stored trace spans."""

    def trace_spans(self, dataset_id: str) -> list[TraceSpan]: ...


class ChangeEvent(Protocol):
    """Read access to what changed: commits, rollouts in progress and changes made by remediations."""

    def config_revisions(self, dataset_id: str) -> list[ConfigRevision]: ...

    def remediation_attempts(self, dataset_id: str) -> list[RemediationAttempt]: ...

    def canary_routes(self, dataset_id: str) -> list[CanaryRoute]: ...


class Reasoning(Protocol):
    """Reads the evidence about a service and proposes what failed and why.

    Raises ReasoningUnavailable when it cannot answer. Its proposals are
    advice: the attribution checks decide what is attributed.
    """

    def propose_attribution(self, packet: EvidencePacket) -> ReasoningResult: ...
