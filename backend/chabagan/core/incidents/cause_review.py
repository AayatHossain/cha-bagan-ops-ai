"""The operator's answer to a cause (statement Sections 7, 9 and 11).

A cause the platform names is a proposal until a human answers it. The
operator can:
- attribute: name the cause. It is "confirmed" when it is the platform's own
  proposal and "corrected" when it is a different one (or one chosen in review);
- decline: refuse the cause and send the incident back to review, with a reason;
- retry: in review, ask the platform to read the evidence again (for example
  after the model was unavailable).

A named cause must exist in the incident's change history with exactly the
values given, so an operator cannot record a cause that never happened.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.attribution.changes import Change, FieldChange
from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.errors import InvalidInput, NotFound
from chabagan.core.incidents.incident import CONFIRMED, CORRECTED, DECLINED, PROPOSED, Incident
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.incidents.records import change_record, field_record
from chabagan.core.roles import CONFIRM_CAUSE, CORRECT_CAUSE, DECLINE_CAUSE, Account

ATTRIBUTE = "attribute"
DECLINE = "decline"
RETRY = "retry"
DECISIONS = (ATTRIBUTE, DECLINE, RETRY)

# The statuses each answer is possible in.
ALLOWED_IN = {
    ATTRIBUTE: {Status.ATTRIBUTED, Status.NEEDS_REVIEW},
    DECLINE: {Status.ATTRIBUTED},
    RETRY: {Status.NEEDS_REVIEW},
}

CAUSE_FIELDS = ("object_kind", "object_name", "field", "previous_value", "current_value", "change_event")


@dataclass(frozen=True)
class CauseReview:
    """The body of POST /incidents/{id}/attribution."""

    actor: str
    decision: str = ATTRIBUTE
    object_kind: str | None = None
    object_name: str | None = None
    field: str | None = None
    previous_value: str | None = None
    current_value: str | None = None
    change_event: str | None = None
    ruled_out: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()  # metric series, log line or trace span ids
    reason: str | None = None


@dataclass(frozen=True)
class NamedCause:
    """The change and field the operator named, found in the change history."""

    change: Change
    field: FieldChange


def check_fields(review: CauseReview) -> None:
    """Field presence comes first in the order of checks (Section 12)."""
    if review.decision not in DECISIONS:
        raise InvalidInput(f"decision must be one of: {', '.join(DECISIONS)}.", f"'{review.decision}' is not a decision.")
    if review.decision == ATTRIBUTE:
        missing = [name for name in CAUSE_FIELDS if not _text(getattr(review, name))]
        if missing:
            raise InvalidInput(
                f"A cause needs: {', '.join(missing)}.",
                "Name the object, the field, the previous and current value, and the change event.",
            )
    if review.decision == DECLINE and not _text(review.reason):
        raise InvalidInput("reason is required to decline a cause.", "Say why the cause is wrong or what is missing.")
    if any(not _text(item) for item in review.ruled_out):
        raise InvalidInput("ruled_out holds an empty entry.", "Each ruled-out alternative needs a short reason.")


def find_named_cause(review: CauseReview, changes: Sequence[Change]) -> NamedCause:
    """Resolve the named change and field. An unknown one is reported, never swapped for a known one."""
    change = next((item for item in changes if item.id == review.change_event), None)
    if change is None:
        known = ", ".join(sorted({item.id for item in changes})) or "none"
        raise NotFound("change event", review.change_event, f"The changes recorded for this incident are: {known}.")
    if (change.object_kind, change.object_name) != (review.object_kind, review.object_name):
        raise NotFound(
            "mesh object",
            f"{review.object_kind}/{review.object_name}",
            f"Change {change.id} touched {change.object_ref}.",
        )
    field = next((item for item in change.fields if item.field == review.field), None)
    if field is None:
        touched = ", ".join(item.field for item in change.fields)
        raise NotFound("field", review.field, f"Change {change.id} touched: {touched}.")
    if (field.previous_value, field.current_value) != (review.previous_value, review.current_value):
        raise InvalidInput(
            "previous_value and current_value do not match the change history.",
            f"Change {change.id} set {field.field} from {field.previous_value} to {field.current_value}.",
        )
    return NamedCause(change, field)


def check_evidence(ids: Sequence[str], known_ids: set[str]) -> None:
    unknown = [record_id for record_id in ids if record_id not in known_ids]
    if unknown:
        raise NotFound("evidence record", ", ".join(unknown), "Cite metric series, log line or trace span ids of this incident.")


def is_confirmation(incident: Incident, named: NamedCause) -> bool:
    """The operator named the cause the platform proposed (or already holds)."""
    cause = incident.cause
    if cause is None or incident.cause_state == DECLINED:
        return False
    return cause["change_event"] == named.change.id and any(
        field["field"] == named.field.field for field in cause["fields"]
    )


def permission_for(review: CauseReview, incident: Incident, named: NamedCause | None) -> str:
    if review.decision == DECLINE:
        return DECLINE_CAUSE
    if review.decision == ATTRIBUTE and named is not None and is_confirmation(incident, named):
        return CONFIRM_CAUSE
    return CORRECT_CAUSE


def check_correction(review: CauseReview, incident: Incident, named: NamedCause) -> None:
    """A correction is saved with who and why, and still needs a ruled-out alternative."""
    if is_confirmation(incident, named):
        return
    if not review.ruled_out:
        raise InvalidInput(
            "ruled_out needs at least one alternative for a cause the platform did not propose.",
            "Name what else could explain the failures and why it does not.",
        )
    if incident.cause_state in (PROPOSED, CONFIRMED, CORRECTED) and not _text(review.reason):
        raise InvalidInput("reason is required to correct the platform's cause.", "Say why the proposed cause is wrong.")


def record_attribution(draft: Draft, incident: Incident, review: CauseReview, named: NamedCause, account: Account) -> None:
    """The human's cause. From review the incident passes through ATTRIBUTING, as the lifecycle requires."""
    confirmed = is_confirmation(incident, named)
    if incident.status is Status.NEEDS_REVIEW:
        draft.add(h.STATUS_CHANGED, account, f"{account.id} gave input in review.", move_to=Status.ATTRIBUTING)
    if confirmed:
        cause = incident.cause
        ruled_out = list(review.ruled_out) or [item["alternative"] + ": " + item["reason"] for item in _lead_ruled_out(incident)]
        note = f"{account.id} confirmed the cause: {_describe(named)}."
    else:
        cause = {**change_record(named.change), "fields": [field_record(named.field)]}
        ruled_out = list(review.ruled_out)
        note = f"{account.id} corrected the cause to {_describe(named)}."
    if review.reason:
        note += f" Reason: {review.reason}"
    data = {
        "decision": CONFIRMED if confirmed else CORRECTED,
        "cause": cause,
        "ruled_out": ruled_out,
        "evidence": list(review.evidence),
        "reason": review.reason,
        "replaces": incident.cause if not confirmed else None,
    }
    move_to = Status.ATTRIBUTED if draft.status is not Status.ATTRIBUTED else None
    draft.add(h.CAUSE_ATTRIBUTED, account, note, move_to=move_to, data=data)


def record_decline(draft: Draft, incident: Incident, review: CauseReview, account: Account) -> None:
    data = {"decision": DECLINED, "reason": review.reason, "declined_cause": incident.cause}
    note = f"{account.id} declined the cause and asked for review. Reason: {review.reason}"
    draft.add(h.CAUSE_DECLINED, account, note, move_to=Status.NEEDS_REVIEW, data=data)


def record_retry_request(draft: Draft, review: CauseReview, account: Account) -> None:
    note = f"{account.id} asked the platform to read the evidence again."
    if review.reason:
        note += f" Reason: {review.reason}"
    draft.add(h.STATUS_CHANGED, account, note, move_to=Status.ATTRIBUTING, data={"reason": review.reason})


def _lead_ruled_out(incident: Incident) -> list[dict]:
    lead = incident.lead_finding
    return list(lead["ruled_out"]) if lead else []


def _describe(named: NamedCause) -> str:
    field = named.field
    return (
        f"{named.change.object_ref} {field.field} {field.previous_value} -> {field.current_value} "
        f"(change {named.change.id})"
    )


def _text(value: str | None) -> bool:
    return bool(value and value.strip())
