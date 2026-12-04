"""The history events of running an action, verifying the recovery and closing the incident (Section 9)."""
from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.errors import (
    ActionNotPending,
    ApprovalRequired,
    CommandRefused,
    RecentHumanChange,
    RefusedByGuard,
)
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.incidents.planning_events import APPROVED, REJECTED
from chabagan.core.planning.guards import ALLOWED, HELD, REFUSED
from chabagan.core.remediation.commands import Result
from chabagan.core.remediation.outbox import OutboxEntry
from chabagan.core.remediation.recovery import Verification
from chabagan.core.roles import Account

RUNNABLE = (ALLOWED, APPROVED)  # an action runs only when the gate allowed it or a person approved it


AUTONOMY_ONLY = {"autonomy", "approval"}  # holds that a raised autonomy level lifts


def effective_state(incident: Incident, action: dict, level: str) -> str:
    """The action's state now. A hold that came only from the autonomy level is lifted once a person raised it to L3."""
    state = incident.action_states[action["id"]]["state"]
    holds = {result["guard"] for result in action["gate"]["results"] if result["outcome"] != "pass"}
    if state == HELD and holds <= AUTONOMY_ONLY and level == "L3":
        return ALLOWED
    return state


def execution_refusal(incident: Incident, action: dict, approvers: list[str], level: str = "L3") -> CommandRefused | None:
    """Why this action may not run now, as one of the answers the caller can tell apart (Section 12)."""
    state = dict(incident.action_states[action["id"]], state=effective_state(incident, action, level))
    if state["state"] in RUNNABLE:
        return None
    if state["state"] == REFUSED:
        guard = next(result for result in action["gate"]["results"] if result["outcome"] == "refuse")
        return RefusedByGuard(f"{action['id']} was refused by the {guard['guard']} guard; it cannot run.", guard["reason"])
    if state["state"] == REJECTED:
        return ActionNotPending(f"{action['id']} was rejected by {state['by']}.", f"Reason: {state['reason']}")
    if state["state"] != HELD:
        return ActionNotPending(f"{action['id']} cannot run.", f"It is {state['state']}.")
    stays = f"The incident stays {incident.status.value}."
    human = next((result for result in action["gate"]["results"] if result["guard"] == "human-change" and result["outcome"] != "pass"), None)
    if human:
        return RecentHumanChange(
            f"{action['id']} was not run: {human['reason']}",
            f"{stays} Approval from {' or '.join(approvers)} is missing. Review the change with its author, then approve or reject the action.",
        )
    reasons = "; ".join(result["reason"] for result in action["gate"]["results"] if result["outcome"] == "hold" and result["guard"] != "approval")
    return ApprovalRequired(
        f"{action['id']} needs approval before it runs.",
        f"{stays} Approval from {' or '.join(approvers)} is missing. Held because: {reasons}",
    )


def record_refusal(draft: Draft, action_id: str, refusal: CommandRefused, account: Account) -> None:
    data = {"kind": "execution", "refusal": type(refusal).__name__, "reason": refusal.message, "detail": refusal.detail}
    draft.add(h.ACTION_REFUSED, account, f"Refused to run for {account.id}: {refusal.message}", entity_id=action_id, data=data)


def record_dispatch(draft: Draft, action: dict, key: str, account: Account) -> None:
    note = f"{account.id} asked to run {action['id']} ({action['title']}). Queued for the worker under key {key}."
    data = {"action_id": action["id"], "idempotency_key": key, "requested_by": account.id}
    draft.add(h.STATUS_CHANGED, account, note, move_to=Status.EXECUTING, entity_id=action["id"], data=data)


def record_replay(draft: Draft, entry: OutboxEntry, account: Account) -> None:
    original = (entry.result or {}).get("outcome", "still queued")
    note = f"{account.id} sent key {entry.key} again. Nothing was applied a second time; the first outcome stands: {original}."
    data = {"idempotency_key": entry.key, "original_outcome": original, "requested_by": account.id}
    draft.add(h.ACTION_REPLAYED, account, note, entity_id=entry.action_id, data=data)


def record_executed(draft: Draft, incident: Incident, entry: OutboxEntry, result: Result, platform: Account) -> None:
    """The audit record of one execution: action, who asked, the evidence behind it, the outcome, before and after."""
    action = entry.payload["action"]
    data = {
        "action_id": action["id"],
        "idempotency_key": entry.key,
        "step": action["step"],
        "target": action.get("target"),
        "requested_by": entry.payload["requested_by"],
        "approved_by": (incident.action_states.get(action["id"]) or {}).get("by"),
        "evidence": entry.payload["evidence"],
        **result.record(),
    }
    note = f"{action['title']}: {result.outcome.replace('_', ' ')}. {result.detail}"
    executing = incident.status is Status.EXECUTING  # someone may have escalated the incident while it waited
    move = Status.VERIFYING if executing and not result.failed else None
    draft.add(h.ACTION_EXECUTED, platform, note, move_to=move, entity_id=action["id"], data=data)
    if result.failed and executing:
        reason = f"{action['id']} could not be applied: {result.detail} A person has to look at the live state."
        draft.add(h.INCIDENT_ESCALATED, platform, f"Automatic handling stopped: {reason}", move_to=Status.ESCALATED,
                  data={"reason": reason, "evidence": entry.payload["evidence"]})


def record_recovered(draft: Draft, verification: Verification, account: Account) -> None:
    note = (
        f"Recovered: the next window shows {verification.error_rate * 100:.2f}% user-visible errors, "
        f"burn {verification.burn_rate:.2f}x, at or below {verification.threshold:g}x. A person can now close the incident."
    )
    draft.add(h.RECOVERY_VERIFIED, account, note, data={"verification": verification.record()})


def record_not_recovered(draft: Draft, incident: Incident, verification: Verification, escalate: bool, account: Account) -> None:
    measured = (
        f"the next window still shows {verification.error_rate * 100:.2f}% user-visible errors "
        f"(burn {verification.burn_rate:.2f}x, above {verification.threshold:g}x)"
    )
    data = {"verification": verification.record()}
    if not escalate:
        note = f"Not recovered: {measured}. The incident stays open and goes back to planning."
        draft.add(h.STATUS_CHANGED, account, note, move_to=Status.PLANNING, data=data)
        return
    why = "the cause was removed but the failures continue" if verification.cause_removed else "another fix did not recover it"
    reason = f"Not recovered: {measured}, and {why}. The platform stops trying and hands the incident to a person."
    evidence = sorted({item for execution in incident.executions for item in execution["evidence"]})
    draft.add(h.INCIDENT_ESCALATED, account, reason, move_to=Status.ESCALATED, data={**data, "reason": reason, "evidence": evidence})


def record_closure_refused(draft: Draft, incident: Incident, reason: str, account: Account) -> None:
    data = {"kind": "closure", "reason": reason}
    draft.add(h.ACTION_REFUSED, account, f"Closure refused for {account.id}: {reason}", entity_id=f"{incident.id}-closure", data=data)


def record_closure(draft: Draft, verification: dict, budget: dict, reason: str | None, account: Account) -> None:
    note = (
        f"{account.id} closed the incident. Recovery: {verification['error_rate'] * 100:.2f}% user-visible errors after the fix. "
        f"Error budget used: {budget['consumed_fraction'] * 100:.2f}% ({budget['failed_requests']:,} failed requests)."
    )
    if reason:
        note += f" Note: {reason}"
    data = {"recovery": verification, "budget_used": budget, "reason": reason}
    draft.add(h.INCIDENT_RESOLVED, account, note, move_to=Status.RESOLVED, data=data)


def record_reopen(draft: Draft, reason: str, account: Account) -> None:
    note = f"{account.id} reopened the incident: {reason}. The first closure stays in the history."
    draft.add(h.STATUS_CHANGED, account, note, move_to=Status.ATTRIBUTING, data={"reopened": True, "reason": reason})
