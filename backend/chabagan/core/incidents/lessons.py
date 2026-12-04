"""Earlier operator corrections, applied when a new incident is attributed (statement R14)."""
from typing import Sequence

from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.learning.corrections import Correction, reconsider
from chabagan.core.roles import Account


def held_by_a_lesson(draft: Draft, finding: dict | None, service: str, corrections: Sequence[Correction],
                     platform: Account, data: dict) -> bool:
    """Send the incident to review when a person corrected this cause before. True when it did.

    The platform never swaps in the person's earlier choice by itself: it names the
    correction and lets a person decide, so a lesson can only make it more careful.
    """
    lesson = reconsider(finding, service, corrections)
    if not lesson.changed:
        return False
    learned = {**data, "learned_from": [item.incident_id for item in lesson.based_on], "learned_outcome": lesson.outcome}
    note = f"The platform would propose {finding['cause']['change_event']}, but an earlier correction applies. {lesson.note}"
    draft.add(h.CAUSE_DECLINED, platform, note, move_to=Status.NEEDS_REVIEW, data=learned)
    return True
