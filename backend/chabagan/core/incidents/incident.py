"""The incident as the platform sees it, rebuilt from its history (Event Sourcing).

Nothing about an incident is stored except its events. Its status, cause,
severity and plan are worked out by reading the events in order, so the
history and the record can never disagree.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

from chabagan.core.incidents import history as h
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.roles import MACHINE

# Where the cause stands. A generated cause is a proposal until a human confirms it (Section 9).
NO_CAUSE = "none"  # the platform declined to name one
PROPOSED = "proposed"  # the platform named one; no human has looked yet
CONFIRMED = "confirmed"  # a human confirmed the platform's cause
CORRECTED = "corrected"  # a human named a different cause, or chose one in review
DECLINED = "declined"  # a human declined the cause and asked for review


@dataclass
class Incident:
    id: str
    dataset_id: str
    service: str
    title: str
    status: Status
    opened_at: datetime
    telemetry_time: datetime  # when the replayed telemetry ends: the moment the platform decided at
    notify: str | None
    detection_reason: str
    recurrence_of: str | None = None
    indicator: dict | None = None
    findings: list[dict] = field(default_factory=list)
    lead: int | None = None  # which finding the incident is about
    reasoning: dict | None = None
    cause: dict | None = None
    cause_state: str = NO_CAUSE
    cause_review: dict | None = None  # the last human answer to the cause: who, when, why
    severity: str | None = None
    severity_reason: str | None = None
    severity_threshold: str | None = None
    severity_set_by_human: bool = False
    blast_radius: dict | None = None
    amplification: dict | None = None
    plan: dict | None = None  # the latest fix plan, with every guard's answer
    action_states: dict[str, dict] = field(default_factory=dict)  # action id -> state, who decided and why
    escalation: dict | None = None  # why automatic handling stopped, kept after a human resumes
    executions: list[dict] = field(default_factory=list)  # the audit record of every action run
    replays: list[dict] = field(default_factory=list)  # requests that repeated a key; nothing was applied again
    verifications: list[dict] = field(default_factory=list)  # every measurement after an action
    recovery_verified: bool = False  # the latest action was followed by a measured recovery
    closures: list[dict] = field(default_factory=list)  # every closure, kept when the incident is reopened
    autonomy_overrides: dict[str, str] = field(default_factory=dict)  # ladder step -> level, set by a person
    agent_notes: list[dict] = field(default_factory=list)  # the agent's questions and flagged injections
    cause_removal: dict | None = None  # R12, fact one: is the causing change undone and live?
    symptom: dict | None = None  # R12, fact two: did the indicator recover and stay recovered?
    two_part: dict | None = None  # the verdict of the two facts together, and its summary
    events: list[HistoryEvent] = field(default_factory=list)

    @property
    def lead_finding(self) -> dict | None:
        return self.findings[self.lead] if self.lead is not None and self.findings else None

    def telemetry_now(self, wall_now: datetime) -> datetime:
        """The replay's own clock: the end of the telemetry plus the time since the replay.

        Ages such as "changed by a human 22 minutes ago" are measured on this
        clock, so a replayed incident is judged as if it were happening now.
        """
        return self.telemetry_time + (wall_now - self.opened_at)


def rebuild(events: Sequence[HistoryEvent]) -> Incident:
    """Read the events in order. The first one is always incident_detected."""
    first = events[0]
    data = first.data
    incident = Incident(
        id=first.incident_id,
        dataset_id=data["dataset_id"],
        service=data["service"],
        title=data["title"],
        status=Status(first.status_after),
        opened_at=first.at,
        telemetry_time=datetime.fromisoformat(data["telemetry_time"]),
        notify=data.get("notify"),
        detection_reason=data["reason"],
        recurrence_of=data.get("recurrence_of"),
    )
    for event in events:
        _apply(incident, event)
        incident.events.append(event)
    return incident


def _apply(incident: Incident, event: HistoryEvent) -> None:
    if event.status_after:
        incident.status = Status(event.status_after)
    data = event.data
    if event.event_type == h.INDICATOR_COMPUTED:
        incident.indicator = dict(data)
    elif event.event_type in (h.CAUSE_ATTRIBUTED, h.CAUSE_DECLINED):
        _apply_cause(incident, event)
    elif event.event_type == h.SEVERITY_CHANGED:
        _apply_severity(incident, event)
    elif event.event_type == h.PLAN_PROPOSED:
        incident.plan = data["plan"]
        incident.action_states = {action["id"]: {"state": action["gate"]["outcome"]} for action in incident.plan["actions"]}
    elif event.event_type in (h.ACTION_APPROVED, h.ACTION_REFUSED) and data.get("decision"):
        # A human's approval or rejection. The gate's own refusals are already in the plan.
        incident.action_states[event.entity_id] = {"state": data["decision"], "by": event.actor, "reason": data.get("reason")}
    elif event.event_type == h.INCIDENT_ESCALATED:
        incident.escalation = {"reason": data["reason"], "by": event.actor, "at": event.at.isoformat(), "evidence": data.get("evidence", [])}
    elif event.event_type == h.ACTION_EXECUTED:
        incident.executions.append({**data, "at": event.at.isoformat()})
        incident.recovery_verified = False
    elif event.event_type == h.ACTION_REPLAYED:
        incident.replays.append({**data, "at": event.at.isoformat()})
    elif event.event_type == h.AUTONOMY_CHANGED:
        incident.autonomy_overrides[data["step"]] = data["level"]
    elif event.event_type in (h.OPERATOR_QUESTION, h.INJECTION_FLAGGED):
        incident.agent_notes.append({"type": event.event_type, "note": event.note, "at": event.at.isoformat(), **data})
    elif event.event_type == h.CAUSE_REMOVAL_CHECKED:
        incident.cause_removal = data["removal"]
    elif event.event_type == h.SYMPTOM_CHECKED:
        incident.symptom = data["symptom"]
        incident.two_part = {"verdict": data["verdict"], "summary": data["summary"],
                             "mechanism_after_fix": data.get("mechanism_after_fix", []), "at": event.at.isoformat()}
    elif event.event_type == h.INCIDENT_RESOLVED:
        incident.closures.append({**data, "by": event.actor, "at": event.at.isoformat()})
    if "verification" in data:
        incident.verifications.append(data["verification"])
        incident.recovery_verified = data["verification"]["recovered"]


def _apply_severity(incident: Incident, event: HistoryEvent) -> None:
    data = event.data
    incident.severity = data["severity"]
    incident.severity_reason = data["reason"]
    incident.severity_threshold = data.get("threshold", incident.severity_threshold)
    incident.severity_set_by_human = event.role != MACHINE
    if "blast_radius" in data:  # the platform's impact assessment
        incident.blast_radius = data["blast_radius"]
        incident.amplification = data["amplification"]


def _apply_cause(incident: Incident, event: HistoryEvent) -> None:
    data = event.data
    if "findings" in data:  # the platform's analysis
        incident.findings = list(data["findings"])
        incident.lead = data.get("lead")
        incident.reasoning = data.get("reasoning")
        incident.cause_review = None  # a fresh analysis has had no human answer yet
    else:
        incident.cause_review = _review(event)
    if event.event_type == h.CAUSE_DECLINED:
        incident.cause = None
        incident.cause_state = DECLINED if data.get("decision") == DECLINED else NO_CAUSE
        return
    incident.cause = data.get("cause")
    incident.cause_state = data.get("decision", PROPOSED)


def _review(event: HistoryEvent) -> dict:
    """A human's confirm, correct or decline, as the incident page shows it."""
    data = event.data
    return {
        "decision": data.get("decision"),
        "actor": event.actor,
        "role": event.role,
        "at": event.at.isoformat(),
        "reason": data.get("reason"),
        "ruled_out": data.get("ruled_out", []),
        "evidence": data.get("evidence", []),
    }
