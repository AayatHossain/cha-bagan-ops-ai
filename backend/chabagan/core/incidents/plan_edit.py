"""A person edits a plan before it runs (statement R15). The edit is a correction, kept in the history.

The edited plan is a new version of the plan. It goes through the safety gate
again, so an edit can never skip a check.
"""
from typing import Mapping

from chabagan.core.incidents.errors import InvalidInput, NotFound
from chabagan.core.planning.ladder import Action, FieldEdit, Plan

ACTION_FIELDS = (
    "id", "step", "title", "why", "target", "repository", "idempotency", "reversible", "reversibility",
    "blast_radius", "blast_radius_detail",
)


def check_edit_fields(changes: Mapping[str, str], reason: str | None) -> None:
    if not changes:
        raise InvalidInput("edits is empty.", "Give at least one field and its new value.")
    if not (reason and reason.strip()):
        raise InvalidInput("reason is required to edit a plan.", "Say why the plan is changed; the edit is kept as a correction.")


def edited_plan(plan: dict, action_id: str, changes: Mapping[str, str], new_plan_id: str) -> tuple[Plan, dict]:
    """The plan with one action's values changed, renumbered as the next version, and the correction record."""
    record = next((item for item in plan["actions"] if item["id"] == action_id), None)
    if record is None:
        raise NotFound("action", action_id, f"Use an action of plan {plan['id']}.")
    known = {edit["field"] for edit in record["edits"]}
    unknown = sorted(set(changes) - known)
    if unknown:
        raise NotFound("field", ", ".join(unknown), f"{action_id} changes: {', '.join(sorted(known)) or 'no field'}.")

    actions = []
    for index, item in enumerate(plan["actions"], start=1):
        action = _action(item, f"{new_plan_id}-A{index}")
        if item["id"] == action_id:
            action = _with_changes(action, changes)
        actions.append(action)
    correction = {
        "edited_from": plan["id"],
        "action_id": action_id,
        "changes": [
            {"field": edit["field"], "planned": edit["new_value"], "edited": changes[edit["field"]]}
            for edit in record["edits"]
            if edit["field"] in changes
        ],
    }
    return Plan(new_plan_id, tuple(actions), tuple(plan.get("notes") or ()), None, plan.get("intent")), correction


def _action(record: dict, new_id: str) -> Action:
    values = {name: record[name] for name in ACTION_FIELDS}
    return Action(**{**values, "id": new_id, "edits": tuple(FieldEdit(**edit) for edit in record["edits"])})


def _with_changes(action: Action, changes: Mapping[str, str]) -> Action:
    edits = tuple(
        FieldEdit(edit.field, edit.current_value, changes.get(edit.field, edit.new_value)) for edit in action.edits
    )
    shown = ", ".join(f"{field.rpartition('.')[2]} -> {value}" for field, value in changes.items())
    return Action(**{**action.__dict__, "edits": edits, "title": f"{action.title} [edited: {shown}]"})
