"""History events (statement Section 9). Every change to an incident is one of these, appended and never rewritten."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Mapping

# The thirteen event types of Section 9.
INCIDENT_DETECTED = "incident_detected"
INDICATOR_COMPUTED = "indicator_computed"
CAUSE_ATTRIBUTED = "cause_attributed"
CAUSE_DECLINED = "cause_declined"
SEVERITY_CHANGED = "severity_changed"
PLAN_PROPOSED = "plan_proposed"
APPROVAL_REQUESTED = "approval_requested"
ACTION_EXECUTED = "action_executed"
ACTION_REPLAYED = "action_replayed"
ACTION_REFUSED = "action_refused"
RECOVERY_VERIFIED = "recovery_verified"
INCIDENT_RESOLVED = "incident_resolved"
INCIDENT_ESCALATED = "incident_escalated"

# Ours, for moves the thirteen do not name.
STATUS_CHANGED = "status_changed"  # a move with no other event, such as "attribution started"
ACTION_APPROVED = "action_approved"  # a named human approved an action held by the safety gate
AUTONOMY_CHANGED = "autonomy_changed"  # a person changed how far the platform may act on its own
AGENT_STARTED = "agent_started"  # a bounded agent run began on the incident
AGENT_STOPPED = "agent_stopped"  # the run ended: finished, waiting for a person, taken over, kill switch or budget
OPERATOR_QUESTION = "operator_question"  # the agent was unsure and asked a person one specific question
CAUSE_REMOVAL_CHECKED = "cause_removal_checked"  # R12: is the change that caused it undone and synced?
SYMPTOM_CHECKED = "symptom_checked"  # R12: did the indicator recover, and stay recovered for the hold period?
INJECTION_FLAGGED = "injection_flagged"  # text in the evidence tried to instruct the agent; it was treated as data


@dataclass(frozen=True)
class HistoryEvent:
    incident_id: str
    entity_id: str  # what the event is about: the incident, a plan or one action
    event_type: str
    actor: str  # the account that acted; the platform has its own account
    role: str
    at: datetime  # when it was recorded, in UTC
    note: str  # a short sentence a human can read
    status_before: str | None = None  # set when the event moves the incident
    status_after: str | None = None
    data: Mapping[str, object] = field(default_factory=dict)  # plain values: before and after, evidence links
    sequence: int = 0  # position in the incident's history, set by the store
