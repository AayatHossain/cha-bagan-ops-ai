"""Run one replayed scenario through the whole chain, the way an operator would (statement R6, Section 14D).

replay -> confirm the cause -> plan -> approve the fix if it is held -> run it
-> the worker applies and measures -> close if it recovered. Every stop is
kept with its reason: a cause in review, a refused fix, an escalation. The
operator here is a demo account; every decision it takes is in the history.
"""
from dataclasses import asdict, dataclass, field

from chabagan.core.incidents.cause_review import CauseReview
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.incidents.service import IncidentService
from chabagan.core.planning.ladder import FALL_BACK, QUARANTINE, ROLL_BACK
from chabagan.core.remediation.service import ActionRequest, RemediationService

FIXES = (FALL_BACK, ROLL_BACK, QUARANTINE)  # the actions that change what failed, least invasive first


@dataclass
class ScenarioRecord:
    dataset_id: str
    incident_id: str | None = None
    detection: str = ""
    notify: str | None = None
    severity: str | None = None
    severity_reason: str | None = None
    cause: dict | None = None
    review_reason: str | None = None
    plan: list[dict] = field(default_factory=list)
    execution: dict | None = None
    verification: dict | None = None
    budget_used: dict | None = None
    escalation: str | None = None
    final_status: str | None = None
    steps: list[str] = field(default_factory=list)  # what was done, in order

    def record(self) -> dict:
        return asdict(self)


def run_scenario(incidents: IncidentService, remediation: RemediationService, dataset_id: str, operator: str) -> ScenarioRecord:
    record = ScenarioRecord(dataset_id)
    decisions = [decision for decision in incidents.replay(dataset_id, operator) if decision.opened]
    if not decisions:
        record.steps.append("replayed: no incident opened")
        return record
    incident = incidents.incident(decisions[0].incident_id)
    record.incident_id, record.detection, record.notify = incident.id, incident.detection_reason, incident.notify
    record.steps.append(f"replayed: {incident.id} opened ({incident.notify})")

    if incident.status is Status.ATTRIBUTED:
        incident = _confirm(incidents, incident, operator)
        record.steps.append(f"{operator} confirmed the cause")
        if incident.plan is None:  # the platform plans by itself after a confirmation when config/agent.yaml says so
            incident = incidents.propose_plan(incident.id, operator)
            record.steps.append(f"{operator} planned the fix: {incident.status.value}")
        else:
            record.steps.append(f"the platform planned the fix: {incident.status.value}")
        incident = _fix(incidents, remediation, incident, operator, record)
    else:
        record.review_reason = (incident.lead_finding or {}).get("review_reason")
        record.steps.append("the cause is in review; nothing is planned without a confirmed cause")

    _summarise(incidents.incident(incident.id), record)
    return record


def _confirm(incidents: IncidentService, incident: Incident, operator: str) -> Incident:
    cause, first = incident.cause, incident.cause["fields"][0]
    review = CauseReview(
        actor=operator, object_kind=cause["object_kind"], object_name=cause["object_name"], field=first["field"],
        previous_value=first["previous_value"], current_value=first["current_value"], change_event=cause["change_event"],
    )
    return incidents.review_cause(incident.id, review)


def _fix(incidents: IncidentService, remediation: RemediationService, incident: Incident, operator: str, record: ScenarioRecord) -> Incident:
    if incident.status is Status.ESCALATED:
        record.steps.append("the platform escalated instead of fixing")
        return incident
    fixes = [action for action in incident.plan["actions"] if action["step"] in FIXES]
    runnable = [action for action in fixes if incident.action_states[action["id"]]["state"] != "refused"]
    if not runnable:
        record.steps.append("no fix can run")
        return incident
    action = runnable[0]
    if incident.action_states[action["id"]]["state"] == "held":
        incidents.decide_action(incident.id, operator, "approve", action["id"], "approved after reading the hold reasons")
        record.steps.append(f"{operator} approved {action['step']} after reading why it was held")
    request = ActionRequest(operator, incident.plan["id"], action["id"], f"{incident.id}-{action['id']}")
    remediation.request_action(incident.id, request)
    remediation.run_pending()
    record.steps.append(f"ran {action['step']}; the worker applied it and measured the next window")
    incident = incidents.incident(incident.id)
    if incident.recovery_verified:
        incident = remediation.close(incident.id, operator, "closed after the measured recovery")
        record.steps.append(f"{operator} closed the incident")
    return incident


def _summarise(incident: Incident, record: ScenarioRecord) -> None:
    record.severity, record.severity_reason = incident.severity, incident.severity_reason
    if incident.cause:
        record.cause = {
            "object": incident.cause["object"],
            "fields": incident.cause["fields"],
            "change_event": incident.cause["change_event"],
            "state": incident.cause_state,
        }
    if incident.plan:
        record.plan = [
            {
                "level": action["level"],
                "step": action["step"],
                "outcome": incident.action_states[action["id"]]["state"],
                "stopped_by": [result["guard"] for result in action["gate"]["results"] if result["outcome"] != "pass"],
            }
            for action in incident.plan["actions"]
        ]
    if incident.executions:
        record.execution = {key: incident.executions[-1][key] for key in ("step", "outcome", "before", "after")}
    if incident.verifications:
        record.verification = incident.verifications[-1]
    if incident.closures:
        record.budget_used = incident.closures[-1]["budget_used"]
    if incident.escalation:
        record.escalation = incident.escalation["reason"]
    record.final_status = incident.status.value
