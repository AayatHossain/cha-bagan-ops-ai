"""Turns incidents, history events and replay decisions into the JSON the API returns."""
from chabagan.adapters.api_json import timestamp
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.replay import ReplayDecision
from chabagan.core.roles import Roles


def decision_to_json(decision: ReplayDecision) -> dict:
    return {
        "service": decision.service,
        "opened": decision.opened,
        "incident_id": decision.incident_id,
        "reason": decision.reason,
        "notify": decision.notify,
        "already_open": decision.already_open,
        "recurrence_of": decision.recurrence_of,
    }


def incident_summary_to_json(incident: Incident) -> dict:
    """One line of the incident list."""
    return {
        "id": incident.id,
        "title": incident.title,
        "dataset_id": incident.dataset_id,
        "service": incident.service,
        "status": incident.status.value,
        "severity": incident.severity,
        "notify": incident.notify,
        "cause_state": incident.cause_state,
        "opened_at": timestamp(incident.opened_at),
        "telemetry_time": timestamp(incident.telemetry_time),
        "recurrence_of": incident.recurrence_of,
    }


def incident_to_json(incident: Incident) -> dict:
    """Everything the incident page shows, read from the stored events only."""
    return {
        **incident_summary_to_json(incident),
        "detection_reason": incident.detection_reason,
        "severity_reason": incident.severity_reason,
        "severity_threshold": incident.severity_threshold,
        "severity_set_by_human": incident.severity_set_by_human,
        "blast_radius": incident.blast_radius,
        "amplification": incident.amplification,
        "plan": incident.plan,
        "action_states": incident.action_states,
        "escalation": incident.escalation,
        "executions": incident.executions,
        "replays": incident.replays,
        "verifications": incident.verifications,
        "cause_removal": incident.cause_removal,
        "symptom": incident.symptom,
        "two_part": incident.two_part,
        "recovery_verified": incident.recovery_verified,
        "closures": incident.closures,
        "autonomy_overrides": incident.autonomy_overrides,
        "agent_notes": incident.agent_notes,
        "indicator": incident.indicator,
        "findings": incident.findings,
        "lead": incident.lead,
        "reasoning": incident.reasoning,
        "cause": incident.cause,
        "cause_review": incident.cause_review,
        "history": [event_to_json(event) for event in incident.events],
    }


def event_to_json(event: HistoryEvent) -> dict:
    return {
        "incident_id": event.incident_id,
        "sequence": event.sequence,
        "entity_id": event.entity_id,
        "event_type": event.event_type,
        "actor": event.actor,
        "role": event.role,
        "at": timestamp(event.at),
        "note": event.note,
        "status_before": event.status_before,
        "status_after": event.status_after,
        "data": event.data,
    }


def roles_to_json(roles: Roles) -> dict:
    return {
        "accounts": [{"id": account.id, "name": account.name, "role": account.role} for account in roles.accounts],
        "permissions": {permission: list(holders) for permission, holders in roles.grants},
    }
