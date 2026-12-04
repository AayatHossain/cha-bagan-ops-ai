"""Ports: what the domain core needs from the outside world.

The core depends on these interfaces only. Adapters implement them.
"""
from datetime import datetime
from typing import Protocol, Sequence

from chabagan.core.agent.trajectory import AgentRun, AgentStep
from chabagan.core.attribution.reasoning import EvidencePacket, ReasoningResult
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.remediation.outbox import OutboxEntry
from chabagan.core.model import (
    CanaryRoute,
    ChangeRecord,
    ConfigRevision,
    CounterSeries,
    Dataset,
    LogLine,
    MetricSeries,
    RemediationAttempt,
    RequestObservation,
    ServiceEntry,
    SyncController,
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

    def counter_series(self, dataset_id: str) -> list[CounterSeries]:
        """Time series at one-minute resolution (Part II data); empty for Part I datasets."""
        ...

    def dataset_context(self, dataset_id: str) -> dict:
        """What the data says about its environment: mesh mode, protocol, stats matcher, sync windows, waypoints."""
        ...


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

    def controllers(self, dataset_id: str) -> list[SyncController]:
        """The GitOps controllers that apply the change history to the cluster."""
        ...

    def change_records(self, dataset_id: str) -> list[ChangeRecord]:
        """Changes from all four sources: git, gitops, the Kubernetes audit log and feature flags."""
        ...


class Reasoning(Protocol):
    """Reads the evidence about a service and proposes what failed and why.

    Raises ReasoningUnavailable when it cannot answer. Its proposals are
    advice: the attribution checks decide what is attributed.
    """

    def propose_attribution(self, packet: EvidencePacket) -> ReasoningResult: ...


class Clock(Protocol):
    """The time the platform records events at."""

    def now(self) -> datetime:
        """Timezone-aware, in UTC."""
        ...


class AuditStore(Protocol):
    """The append-only history of every incident. Events are added, never changed or removed."""

    def new_incident_id(self) -> str: ...

    def append(
        self, events: Sequence[HistoryEvent], expected_count: int, outbox: Sequence[OutboxEntry] = ()
    ) -> list[HistoryEvent]:
        """Add events after the incident's existing ones, all or none.

        expected_count is how many events the writer read. If another write
        came first, ConcurrentChange is raised and nothing is added. Outbox
        entries are saved in the same transaction (Transactional Outbox).
        """
        ...

    def incident_events(self, incident_id: str) -> list[HistoryEvent]: ...

    def entity_events(self, entity_id: str) -> list[HistoryEvent]:
        """Events about one incident, plan or action."""
        ...

    def all_events(self) -> list[HistoryEvent]: ...


class Notification(Protocol):
    """Listens to new history events and tells people: a page, a ticket, an approval request."""

    def on_events(self, events: Sequence[HistoryEvent]) -> None: ...


class Outbox(Protocol):
    """Requests to act, waiting for the worker. Each is claimed by one worker only."""

    def find(self, key: str) -> OutboxEntry | None: ...

    def claim_next(self, now: datetime, stale_after_seconds: float) -> OutboxEntry | None:
        """The oldest pending entry, or one whose worker stopped mid-way, marked as running."""
        ...

    def finish(self, key: str, result: dict) -> None: ...

    def heartbeat(self, now: datetime) -> None:
        """The worker is alive."""
        ...


class Remediation(Protocol):
    """Changes the running system. Today a simulated cluster: no real cluster is ever touched."""

    def current_value(self, dataset_id: str, target: str, field: str) -> str | None:
        """None when nothing has changed it since the replayed telemetry."""
        ...

    def set_value(self, dataset_id: str, target: str, field: str, value: str) -> None: ...


class Aftermath(Protocol):
    """The telemetry that follows an action, so a recovery is measured, never assumed."""

    def next_window(self, source_dataset_id: str, label: str, healed: str | None) -> str:
        """Store the next window of requests and return its dataset id.

        healed names the failing population the action removed ("user_visible",
        "canary"), or None when the action changed nothing that failed.
        """
        ...


class TrajectoryStore(Protocol):
    """Agent runs and every step they took. Steps are only added, so a run can be replayed step by step."""

    def new_run(self, incident_id: str, policy: str, started_by: str, at: datetime) -> AgentRun: ...

    def claim_queued(self) -> AgentRun | None:
        """The oldest queued run, marked as running. Each run is claimed once."""
        ...

    def add_step(self, step: AgentStep) -> None: ...

    def end_run(self, run_id: str, status: str, reason: str, at: datetime) -> None: ...

    def request_stop(self, run_id: str, by: str) -> None:
        """A person takes the run over: it stops before its next step."""
        ...

    def run(self, run_id: str) -> AgentRun | None: ...

    def runs(self, incident_id: str) -> list[AgentRun]: ...

    def steps(self, run_id: str) -> list[AgentStep]: ...


class Controls(Protocol):
    """The platform-wide kill switch, with who set it, when and why."""

    def kill_switch(self) -> dict:
        """{"on": bool, "by": ..., "role": ..., "at": ..., "reason": ...}"""
        ...

    def set_kill_switch(self, on: bool, by: str, role: str, reason: str, at: datetime) -> dict: ...
