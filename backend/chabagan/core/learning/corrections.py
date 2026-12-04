"""Operator corrections, reused (statement R14): a cause a person corrected changes a later decision.

When a person replaced the platform's cause with another change, that is kept
as a lesson for the same service and failure mode. Later, if the platform is
about to propose the change the person rejected, it sends the incident to
review instead and says why; if the change the person chose is among the
suspects, it is ranked first. Either way the decision names the correction it
followed, so a person can see what was learned and from whom.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Sequence

from chabagan.core.incidents import history as h
from chabagan.core.incidents.incident import CORRECTED, Incident

UNCHANGED, SEND_TO_REVIEW, PREFER = "unchanged", "send_to_review", "prefer"


@dataclass(frozen=True)
class Correction:
    incident_id: str
    service: str
    mode: str | None  # the failure mode of the incident's lead finding
    rejected: str | None  # the change the platform had proposed
    chosen: str  # the change the person named instead
    chosen_object: str | None
    by: str
    reason: str | None
    at: datetime

    def describe(self) -> str:
        why = f": {self.reason}" if self.reason else ""
        replaced = f"replaced {self.rejected} with {self.chosen}" if self.rejected else f"named {self.chosen}"
        return f"On {self.incident_id}, {self.by} {replaced}{why}"


@dataclass(frozen=True)
class Reconsideration:
    """What a later decision becomes once the corrections are taken into account."""

    outcome: str  # UNCHANGED, SEND_TO_REVIEW or PREFER
    note: str
    proposed: str | None  # the change the platform would propose now
    based_on: tuple[Correction, ...] = field(default_factory=tuple)

    @property
    def changed(self) -> bool:
        return self.outcome != UNCHANGED


def corrections_from(incidents: Iterable[Incident]) -> list[Correction]:
    """Every correction a person made, read from the incidents' histories."""
    found = []
    for incident in incidents:
        mode = (incident.lead_finding or {}).get("mode")
        for event in incident.events:
            data = event.data
            if event.event_type == h.CAUSE_ATTRIBUTED and data.get("decision") == CORRECTED and data.get("cause"):
                found.append(Correction(
                    incident_id=incident.id,
                    service=incident.service,
                    mode=mode,
                    rejected=(data.get("replaces") or {}).get("change_event"),
                    chosen=data["cause"]["change_event"],
                    chosen_object=data["cause"].get("object"),
                    by=event.actor,
                    reason=data.get("reason"),
                    at=event.at,
                ))
    return found


def reconsider(finding: dict | None, service: str, corrections: Sequence[Correction], incident_id: str | None = None) -> Reconsideration:
    """The platform's lead finding (a finding record), checked against what people corrected before."""
    if not finding or not finding.get("cause"):
        return Reconsideration(UNCHANGED, "", None)
    proposed = finding["cause"]["change_event"]
    lessons = _relevant(corrections, service, finding.get("mode"), incident_id)
    rejected = [lesson for lesson in lessons if lesson.rejected == proposed]
    if rejected:
        lesson = rejected[-1]
        note = (f"A person rejected {proposed} for this failure before. {lesson.describe()}. "
                f"The platform does not propose it again on its own: a person decides.")
        return Reconsideration(SEND_TO_REVIEW, note, proposed, (lesson,))
    candidates = {candidate["change_event"] for candidate in finding.get("candidates") or []}
    chosen = [lesson for lesson in lessons if lesson.chosen in candidates and lesson.chosen != proposed]
    if chosen:
        lesson = chosen[-1]
        note = f"{lesson.chosen} is ranked first: {lesson.describe()}."
        return Reconsideration(PREFER, note, lesson.chosen, (lesson,))
    return Reconsideration(UNCHANGED, "", proposed)


def rerank(suspects: Sequence[dict], service: str, mode: str | None, corrections: Sequence[Correction]) -> tuple[list[dict], str]:
    """A ranked list of suspects ({"change_event": ...}), with a change a person chose before moved to the top."""
    lessons = _relevant(corrections, service, mode, None)
    chosen = {lesson.chosen: lesson for lesson in lessons}
    first = [suspect for suspect in suspects if suspect.get("change_event") in chosen]
    if not first:
        return list(suspects), ""
    lesson = chosen[first[0]["change_event"]]
    rest = [suspect for suspect in suspects if suspect is not first[0]]
    return [first[0], *rest], f"{lesson.chosen} is ranked first: {lesson.describe()}."


def _relevant(corrections: Sequence[Correction], service: str, mode: str | None, incident_id: str | None) -> list[Correction]:
    """Corrections on other incidents of the same service and failure mode, oldest first."""
    return sorted(
        (lesson for lesson in corrections if lesson.service == service and lesson.mode == mode and lesson.incident_id != incident_id),
        key=lambda lesson: lesson.at,
    )
