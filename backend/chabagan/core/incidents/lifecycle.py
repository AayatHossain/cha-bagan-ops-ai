"""The incident lifecycle (statement Section 9).

The ten statuses and the moves between them. A status changes only through
`check_move`, so a move the table does not allow cannot happen: the caller
gets TransitionNotAllowed and the incident keeps its status.
"""
from enum import Enum

from chabagan.core.incidents.errors import TransitionNotAllowed


class Status(str, Enum):
    DETECTED = "DETECTED"  # anomaly found, cause not yet claimed
    ATTRIBUTING = "ATTRIBUTING"  # evidence is being correlated
    ATTRIBUTED = "ATTRIBUTED"  # a cause is claimed with evidence and a ruled-out alternative
    NEEDS_REVIEW = "NEEDS_REVIEW"  # the platform could not attribute, or a human must choose
    PLANNING = "PLANNING"  # a ladder plan is being assembled
    AWAITING_APPROVAL = "AWAITING_APPROVAL"  # the plan has an action that needs a human's approval
    EXECUTING = "EXECUTING"  # an approved action is being applied
    VERIFYING = "VERIFYING"  # waiting to see the indicator recover
    RESOLVED = "RESOLVED"  # recovered, recorded, and closed by a human
    ESCALATED = "ESCALATED"  # automatic handling stopped; a human owns the outcome


S = Status
# Each status and the statuses it may move to. Two moves beyond the Section 9
# table: an operator may decline a claimed cause (ATTRIBUTED -> NEEDS_REVIEW,
# Section 11 "move an incident back to review"), and an approval may be
# escalated or time out (AWAITING_APPROVAL -> ESCALATED, Section 20).
ALLOWED_MOVES: dict[Status, frozenset[Status]] = {
    S.DETECTED: frozenset({S.ATTRIBUTING}),
    S.ATTRIBUTING: frozenset({S.ATTRIBUTED, S.NEEDS_REVIEW}),
    S.ATTRIBUTED: frozenset({S.PLANNING, S.NEEDS_REVIEW}),
    S.NEEDS_REVIEW: frozenset({S.ATTRIBUTING}),
    S.PLANNING: frozenset({S.AWAITING_APPROVAL, S.EXECUTING, S.ESCALATED}),
    S.AWAITING_APPROVAL: frozenset({S.EXECUTING, S.NEEDS_REVIEW, S.ESCALATED}),
    S.EXECUTING: frozenset({S.VERIFYING, S.ESCALATED}),
    S.VERIFYING: frozenset({S.RESOLVED, S.PLANNING, S.ESCALATED}),
    S.RESOLVED: frozenset({S.ATTRIBUTING}),  # reopened, keeping the first closure
    S.ESCALATED: frozenset({S.PLANNING}),  # a human resumes
}

# The statuses in which the platform still works on the incident.
OPEN_STATUSES = frozenset(set(Status) - {S.RESOLVED})


def check_move(current: Status, target: Status) -> None:
    if target not in ALLOWED_MOVES[current]:
        raise TransitionNotAllowed(current.value, target.value)


def check_status(current: Status, expected: set[Status], action: str) -> None:
    """A command that is valid only in some statuses."""
    if current not in expected:
        raise TransitionNotAllowed(current.value, None, action, sorted(status.value for status in expected))
