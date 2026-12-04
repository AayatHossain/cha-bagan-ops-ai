"""Builds a fix plan from the incident's cause, lead finding and blast radius.

Only actions that fit what failed are proposed, and never "restart the
service". An action that was already tried and did not recover the service is
not proposed again; the plan escalates instead.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.attribution.changes import COMMIT, REMEDIATION, Change
from chabagan.core.model import CanaryRoute
from chabagan.core.planning.ladder import (
    ESCALATE,
    FALL_BACK,
    IDEMPOTENT,
    NON_IDEMPOTENT,
    QUARANTINE,
    RETRY,
    ROLL_BACK,
    SHED_LOAD,
    Action,
    FieldEdit,
    Plan,
    subset_weight_field,
)
from chabagan.core.planning.safety_config import SafetyConfig
from chabagan.core.verification.two_part import CAUSE_PRESENT, METASTABLE


@dataclass(frozen=True)
class PlanInput:
    plan_id: str
    service: str
    cause: dict | None  # the incident's cause record
    lead: dict | None  # the incident's lead finding record
    blast_radius: dict  # the incident's blast radius record
    changes: Sequence[Change]
    canary_routes: Sequence[CanaryRoute]
    two_part: dict | None = None  # R12: the latest "cause removed / symptom resolved" verdict, when one was recorded


def build_plan(given: PlanInput, safety: SafetyConfig) -> Plan:
    candidates, notes = [], []
    metastable = (given.two_part or {}).get("verdict") == METASTABLE
    retry = None if metastable else _retry(given, safety)  # more retries feed a storm that sustains itself
    if retry:
        candidates.append(retry)
    if metastable:
        candidates.append(_shed_load(given))
    fall_back = _fall_back(given)
    if fall_back:
        candidates.append(fall_back)
    roll_back, roll_back_note = _already_removed(given) or _roll_back(given)
    if roll_back:
        candidates.append(roll_back)
    if roll_back_note:
        notes.append(roll_back_note)
    quarantine = _quarantine(given)
    if quarantine:
        candidates.append(quarantine)
    candidates.append(_escalate(given))

    ordered = sorted(candidates, key=lambda action: action.level)
    actions = tuple(_numbered(action, given.plan_id, index) for index, action in enumerate(ordered, start=1))
    return Plan(
        id=given.plan_id,
        actions=actions,
        notes=tuple(notes),
        escalate_reason=None if metastable else roll_back_note,  # shedding load is a way forward: it waits for a person
        intent=(given.lead or {}).get("intent"),
    )


def _retry(given: PlanInput, safety: SafetyConfig) -> Action | None:
    routes = [route["route"] for route in given.blast_radius["routes"]]
    if not routes:
        return None
    unsafe = [route for route in routes if not safety.is_idempotent_route(route)]
    if unsafe:
        idempotency, reversible = NON_IDEMPOTENT, False
        reversibility = f"Cannot be undone: a request sent again on {', '.join(unsafe)} may take effect twice (a charge or a refund)."
    else:
        idempotency, reversible = IDEMPOTENT, True
        reversibility = "Nothing to undo: the requests only read state."
    return Action(
        id="",
        step=RETRY,
        title=f"Retry the failed requests with backoff once the cause is fixed ({len(routes)} routes)",
        why="Users whose requests failed get an answer without sending them again by hand.",
        target=None,
        repository=None,
        edits=(),
        idempotency=idempotency,
        reversible=reversible,
        reversibility=reversibility,
        blast_radius="route",
        blast_radius_detail=", ".join(routes),
    )


def _fall_back(given: PlanInput) -> Action | None:
    lead = given.lead or {}
    route = next((item for item in given.canary_routes if item.route == lead.get("canary_route")), None)
    if not lead.get("subset") or route is None:
        return None
    return Action(
        id="",
        step=FALL_BACK,
        title=f"Send all traffic to the stable subset: set the {route.subset} weight on {route.route} to 0",
        why=f"Every request on the {route.subset} subset fails; the stable subset is healthy.",
        target=route.route,
        repository=_repository(given.changes, route.route),
        edits=(FieldEdit(subset_weight_field(route.subset), f"{route.weight_percent:g}", "0"),),
        idempotency=IDEMPOTENT,
        reversible=True,
        reversibility=f"Set the {route.subset} weight back to {route.weight_percent:g}.",
        blast_radius="canary subset",
        blast_radius_detail=f"{route.subset} of {lead.get('upstream') or given.service}",
    )


def _roll_back(given: PlanInput) -> tuple[Action | None, str | None]:
    cause = given.cause
    if cause is None:
        return None, None
    if cause["change_kind"] == REMEDIATION:
        return None, (
            f"The live value of {cause['object']} was set by an earlier fix ({cause['change_event']}: {cause['message']}). "
            "That fix did not recover the service, so it is not tried again."
        )
    edits = tuple(FieldEdit(field["field"], field["current_value"], field["previous_value"]) for field in cause["fields"])
    tried = _already_tried(given.changes, cause["object"], edits)
    if tried:
        return None, (
            f"Rolling back {cause['object']} to {_values(edits)} was already done at {tried.committed_at:%H:%M} UTC "
            f"({tried.message}), and the failures continued. It is not tried again."
        )
    radius = given.blast_radius
    action = Action(
        id="",
        step=ROLL_BACK,
        title=f"Roll back {cause['object']}: {_values(edits)} (undoing {cause['change_event']})",
        why=f"Change {cause['change_event']} is the attributed cause of the failures.",
        target=cause["object"],
        repository=cause.get("repository"),
        edits=edits,
        idempotency=IDEMPOTENT,
        reversible=True,
        reversibility=f"Re-apply {cause['change_event']}: " + ", ".join(f"{edit.field} {edit.new_value} -> {edit.current_value}" for edit in edits),
        blast_radius=radius["scope"],
        blast_radius_detail=radius["scope_name"],
    )
    return action, None


def _already_removed(given: PlanInput) -> tuple[None, str] | None:
    """The cause is already undone and live: rolling it back again would be the loop R12 forbids."""
    two_part = given.two_part or {}
    if two_part.get("verdict") in (None, CAUSE_PRESENT):
        return None
    return None, f"No roll back: the cause is already removed. {two_part['summary']}"


def _shed_load(given: PlanInput) -> Action:
    """Cause removed, symptom persists: turn the extra load away so the upstream can drain. A person decides."""
    lead, radius = given.lead or {}, given.blast_radius
    upstream = lead.get("upstream") or given.service
    callers = ", ".join(radius.get("services") or [given.service])
    return Action(
        id="",
        step=SHED_LOAD,
        title=f"Shed load on {upstream}: turn off retries from {callers} until the burn stays low",
        why="The cause is gone but the failures sustain themselves; every retry adds to the overload.",
        target=f"VirtualService/{upstream}",
        repository=None,
        edits=(FieldEdit("http.retries.attempts", "as configured", "0"),),
        idempotency=IDEMPOTENT,
        reversible=True,
        reversibility="Set http.retries.attempts back to the configured value once the symptom has resolved.",
        blast_radius=radius.get("scope", "service"),
        blast_radius_detail=radius.get("scope_name", given.service),
    )


def _quarantine(given: PlanInput) -> Action | None:
    pod = (given.lead or {}).get("pod")
    if not pod:
        return None
    return Action(
        id="",
        step=QUARANTINE,
        title=f"Take pod {pod} out of the service endpoints (label it quarantined)",
        why="One pod fails while the other replicas are healthy.",
        target=f"Pod/{pod}",
        repository=None,
        edits=(FieldEdit("label quarantine", "absent", "true"),),
        idempotency=IDEMPOTENT,
        reversible=True,
        reversibility="Remove the label; the pod rejoins the endpoints.",
        blast_radius="pod",
        blast_radius_detail=pod,
    )


def _escalate(given: PlanInput) -> Action:
    return Action(
        id="",
        step=ESCALATE,
        title="Escalate to the on-call engineer with the evidence",
        why="The last rung: a human owns the outcome when nothing above can run.",
        target=None,
        repository=None,
        edits=(),
        idempotency=IDEMPOTENT,
        reversible=True,
        reversibility="Nothing changes in the cluster.",
        blast_radius="none",
        blast_radius_detail="no system is changed",
    )


def _already_tried(changes: Sequence[Change], target: str, edits: Sequence[FieldEdit]) -> Change | None:
    """An earlier remediation that set the same object to the values this rollback would set."""
    wanted = {(edit.field, edit.new_value) for edit in edits}
    for change in changes:
        applied = {(field.field, field.current_value) for field in change.fields}
        if change.kind == REMEDIATION and change.object_ref == target and applied & wanted:
            return change
    return None


def _repository(changes: Sequence[Change], target: str) -> str | None:
    return next((change.repository for change in changes if change.kind == COMMIT and change.object_ref == target), None)


def _values(edits: Sequence[FieldEdit]) -> str:
    return ", ".join(f"{edit.field.rpartition('.')[2]} {edit.current_value} -> {edit.new_value}" for edit in edits)


def _numbered(action: Action, plan_id: str, index: int) -> Action:
    return Action(**{**action.__dict__, "id": f"{plan_id}-A{index}"})
