"""Did a self-healing controller put back a value the platform applied? (statement 14B, alert 3)

Only evidence counts: the platform's own execution record (what it set, and
when) and a later write to the same field by a self-healing controller. A
revert is current while the controller's value is still the live one; it ends
when a later write puts the platform's value back (for example once the fix
lands in Git and the controller applies it).
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

from chabagan.core.incidents.incident import Incident
from chabagan.core.remediation.commands import APPLIED

PLATFORM_WRITER = "platform"


@dataclass(frozen=True)
class ClusterWrite:
    """One write to one field of one object in the (simulated) cluster."""

    dataset_id: str
    target: str  # "Kind/name"
    field: str
    value: str
    writer: str
    at: datetime
    self_healing: bool = False  # True: a GitOps controller putting Git's value back over drift
    incident_id: str | None = None  # set on the platform's own writes
    action_id: str | None = None


@dataclass(frozen=True)
class Revert:
    incident_id: str
    action_id: str
    service: str
    target: str
    field: str
    applied_value: str  # what the platform set
    live_value: str  # what the controller put back
    applied_at: datetime
    controller: str
    reverted_at: datetime

    def record(self) -> dict:
        return {
            **self.__dict__,
            "applied_at": self.applied_at.isoformat(),
            "reverted_at": self.reverted_at.isoformat(),
        }


def platform_writes(incidents: Iterable[Incident]) -> list[ClusterWrite]:
    """Every value the platform applied, read from the execution records in the history."""
    return [
        ClusterWrite(incident.dataset_id, execution["target"], field, value, PLATFORM_WRITER,
                     datetime.fromisoformat(execution["at"]), incident_id=incident.id, action_id=execution["action_id"])
        for incident in incidents
        for execution in incident.executions
        if execution.get("outcome") == APPLIED and execution.get("target")
        for field, value in (execution.get("after") or {}).items()
    ]


def current_reverts(incidents: Sequence[Incident], controller_writes: Sequence[ClusterWrite]) -> list[Revert]:
    """The platform's applied values that a self-healing controller has overwritten and that are still overwritten."""
    services = {incident.id: incident.service for incident in incidents}
    by_field: dict[tuple, list[ClusterWrite]] = {}
    for write in [*platform_writes(incidents), *controller_writes]:
        by_field.setdefault((write.dataset_id, write.target, write.field), []).append(write)
    reverts = []
    for writes in by_field.values():
        ordered = sorted(writes, key=lambda write: write.at)
        last = ordered[-1]
        applied = next((write for write in reversed(ordered) if write.writer == PLATFORM_WRITER), None)
        if last.self_healing and applied is not None and applied.at < last.at and last.value != applied.value:
            reverts.append(Revert(applied.incident_id, applied.action_id, services.get(applied.incident_id, ""), last.target,
                                  last.field, applied.value, last.value, applied.at, last.writer, last.at))
    return sorted(reverts, key=lambda revert: revert.reverted_at)


def reverts_seen(incidents: Sequence[Incident], controller_writes: Sequence[ClusterWrite]) -> int:
    """How many controller writes ever overwrote a value the platform had applied (current or not)."""
    applied = platform_writes(incidents)
    return sum(
        1
        for write in controller_writes
        if write.self_healing and any(
            mine.dataset_id == write.dataset_id and mine.target == write.target and mine.field == write.field
            and mine.at < write.at and mine.value != write.value
            for mine in applied
        )
    )
