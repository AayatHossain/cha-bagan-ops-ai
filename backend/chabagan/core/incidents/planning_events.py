"""A fix plan on the incident: proposed, held for approval, refused or escalated (statement R4, Section 9).

The plan is written once with every guard's answer. Each refused action gets
an action_refused event, each held one an approval_requested event, and the
incident escalates when its fix cannot run or was already tried.
"""
from typing import Mapping

from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.errors import ActionNotPending, InvalidInput, NotFound, RefusedByGuard
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.planning.guards import HELD, REFUSED, GateDecision
from chabagan.core.planning.ladder import Plan
from chabagan.core.roles import Account

APPROVE, REJECT, ESCALATE_DECISION = "approve", "reject", "escalate"
DECISIONS = (APPROVE, REJECT, ESCALATE_DECISION)
APPROVED, REJECTED = "approved", "rejected"


def record_plan(
    draft: Draft,
    incident: Incident,
    plan: Plan,
    gate: Mapping[str, GateDecision],
    account: Account,
    platform: Account,
    correction: dict | None = None,
) -> None:
    move = Status.PLANNING if incident.status is Status.ATTRIBUTED else None
    verb = f"edited plan {correction['edited_from']} into" if correction else "proposed plan"
    note = f"{account.id} {verb} {plan.id}: " + "; ".join(
        f"{action.level}. {action.step} ({gate[action.id].outcome})" for action in plan.actions
    )
    if correction:
        note += f". Correction: {_changes_text(correction)}. Reason: {correction['reason']}"
    data = {"plan": {**plan_record(plan, gate), "correction": correction}}
    draft.add(h.PLAN_PROPOSED, account, note, move_to=move, entity_id=plan.id, data=data)

    for action in plan.actions:
        decision = gate[action.id]
        if decision.outcome == REFUSED:
            _record_gate_refusal(draft, action.id, decision, platform)
    held = [action for action in plan.actions if gate[action.id].outcome == HELD]
    for index, action in enumerate(held):
        reasons = " ".join(result.reason for result in gate[action.id].stopping)
        move_to = Status.AWAITING_APPROVAL if index == 0 and draft.status is not Status.AWAITING_APPROVAL else None
        draft.add(h.APPROVAL_REQUESTED, platform, f"{action.title}: held. {reasons}", move_to=move_to, entity_id=action.id)

    escalation = _escalation_reason(plan, gate)
    if escalation:
        data = {"reason": escalation, "evidence": _evidence_bundle(incident, gate), "cause": incident.cause}
        draft.add(h.INCIDENT_ESCALATED, platform, f"Automatic handling stopped: {escalation}", move_to=Status.ESCALATED, data=data)


def plan_record(plan: Plan, gate: Mapping[str, GateDecision]) -> dict:
    return {
        "id": plan.id,
        "actions": [{**action.record(), "gate": gate[action.id].record()} for action in plan.actions],
        "notes": list(plan.notes),
        "intent": plan.intent,
        "reading_taken": _reading_taken(plan.intent),
    }


def check_decision_fields(decision: str, action_id: str | None, reason: str | None) -> None:
    if decision not in DECISIONS:
        raise InvalidInput(f"decision must be one of: {', '.join(DECISIONS)}.", f"'{decision}' is not a decision.")
    if decision in (APPROVE, REJECT) and not action_id:
        raise InvalidInput("action_id is required to approve or reject.", "Name the action, for example INC-001-P1-A2.")
    if decision in (REJECT, ESCALATE_DECISION) and not (reason and reason.strip()):
        raise InvalidInput(f"reason is required to {decision}.", "Say why.")


def find_action(incident: Incident, action_id: str) -> dict:
    actions = (incident.plan or {}).get("actions", [])
    found = next((action for action in actions if action["id"] == action_id), None)
    if found is None:
        raise NotFound("action", action_id, "Use an action id of the incident's current plan.")
    return found


def check_pending(incident: Incident, action: dict) -> None:
    state = incident.action_states[action["id"]]
    if state["state"] == REFUSED:
        refusal = next(result for result in action["gate"]["results"] if result["outcome"] == "refuse")
        raise RefusedByGuard(
            f"{action['id']} was refused by the {refusal['guard']} guard; an approval cannot override it.",
            refusal["reason"],
        )
    if state["state"] != HELD:
        raise ActionNotPending(f"{action['id']} is not waiting for a decision.", f"It is {state['state']}.")


def record_approval(draft: Draft, action: dict, reason: str | None, account: Account) -> None:
    note = f"{account.id} approved {action['id']}: {action['title']}."
    if reason:
        note += f" Reason: {reason}"
    draft.add(h.ACTION_APPROVED, account, note, entity_id=action["id"], data={"decision": APPROVED, "reason": reason})


def record_rejection(draft: Draft, action: dict, reason: str, account: Account) -> None:
    note = f"{account.id} rejected {action['id']}: {action['title']}. Reason: {reason}"
    draft.add(h.ACTION_REFUSED, account, note, entity_id=action["id"], data={"decision": REJECTED, "reason": reason})


def record_human_escalation(draft: Draft, reason: str, account: Account) -> None:
    draft.add(h.INCIDENT_ESCALATED, account, f"{account.id} escalated: {reason}", move_to=Status.ESCALATED, data={"reason": reason, "evidence": []})


def record_resume(draft: Draft, incident: Incident, reason: str | None, account: Account) -> None:
    kept = (incident.escalation or {}).get("reason", "no reason recorded")
    note = f"{account.id} took ownership and resumed planning. The escalation reason is kept: {kept}"
    if reason:
        note += f" Reason: {reason}"
    draft.add(h.STATUS_CHANGED, account, note, move_to=Status.PLANNING, data={"resumed": True, "reason": reason})


def _changes_text(correction: dict) -> str:
    return ", ".join(f"{change['field']} {change['planned']} -> {change['edited']}" for change in correction["changes"])


def _record_gate_refusal(draft: Draft, action_id: str, decision: GateDecision, platform: Account) -> None:
    refusal = next(result for result in decision.results if result.outcome == "refuse")
    note = f"Refused by the {refusal.guard} guard: {refusal.reason}"
    data = {"guard": refusal.guard, "reason": refusal.reason, "evidence": list(refusal.evidence)}
    draft.add(h.ACTION_REFUSED, platform, note, entity_id=action_id, data=data)


def _evidence_bundle(incident: Incident, gate: Mapping[str, GateDecision]) -> list[str]:
    """Everything a human needs to take over: the guards' evidence, the finding's evidence and the cause's change."""
    from_guards = [item for decision in gate.values() for result in decision.stopping for item in result.evidence]
    from_finding = [item["record_id"] for item in (incident.lead_finding or {}).get("evidence", [])]
    from_cause = [incident.cause["change_event"]] if incident.cause else []
    return list(dict.fromkeys([*from_guards, *from_finding, *from_cause]))


def _escalation_reason(plan: Plan, gate: Mapping[str, GateDecision]) -> str | None:
    if plan.escalate_reason:
        return plan.escalate_reason
    refused = [action for action in plan.actions if gate[action.id].outcome == REFUSED]
    if refused:
        return "; ".join(f"{action.title} was refused by the {gate[action.id].stopping[0].guard} guard" for action in refused) + "."
    return None


def _reading_taken(intent: dict | None) -> str:
    if not intent:
        return "No reading of the change's intent is available. The rules decide on the author, the time and the commit message."
    return (
        f"The model read the change as {intent['reading']}: {intent['reason']} "
        "The plan keeps this as evidence only. Holds come from the human-change and emergency rules, which do not depend on it."
    )
