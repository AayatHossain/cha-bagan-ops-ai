"""Replaying a dataset: observe, attribute, then decide by itself whether there is an incident.

This is the chain the statement asks for: the telemetry goes in, and the
platform opens an incident only when the evidence calls for one. Each stage
leaves an event behind, so the history shows how the decision was reached.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.attribution.attribute import ServiceAttribution
from chabagan.core.attribution.finding import ATTRIBUTED
from chabagan.core.impact.assess import Impact
from chabagan.core.incidents import history as h
from chabagan.core.incidents.detection import Detection
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.incident import PROPOSED, Incident
from chabagan.core.incidents.lessons import held_by_a_lesson
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.incidents.severity_events import record_impact
from chabagan.core.learning.corrections import Correction
from chabagan.core.incidents.records import finding_record, indicator_record, reasoning_record
from chabagan.core.model import Dataset
from chabagan.core.observe import ServiceObservation
from chabagan.core.roles import Account


@dataclass(frozen=True)
class ReplayDecision:
    """What a replay decided for one service, recorded or not."""

    service: str
    opened: bool
    incident_id: str | None
    reason: str
    notify: str | None
    already_open: bool = False  # an open incident already covers this failure; no duplicate was opened
    recurrence_of: str | None = None


def open_incident(
    draft: Draft,
    dataset: Dataset,
    observation: ServiceObservation,
    attribution: ServiceAttribution,
    detection: Detection,
    platform: Account,
    recurrence_of: str | None,
    impact: Impact,
    corrections: Sequence[Correction] = (),
) -> None:
    """The first events of a new incident: detected, measured, attributed or declined, then its severity."""
    lead = detection.lead
    data = {
        "dataset_id": dataset.id,
        "service": observation.slo.service,
        "title": _title(observation.slo.service, lead),
        "telemetry_time": dataset.window_end.isoformat(),
        "notify": detection.notify,
        "reason": detection.reason,
        "recurrence_of": recurrence_of,
    }
    note = f"{detection.reason} Notification: {detection.notify}."
    if recurrence_of:
        note += f" The same failure was closed before in {recurrence_of}; this is a recurrence."
    draft.add(h.INCIDENT_DETECTED, platform, note, move_to=Status.DETECTED, data=data)
    draft.add(h.INDICATOR_COMPUTED, platform, _indicator_note(observation), data=indicator_record(observation))
    draft.add(h.STATUS_CHANGED, platform, "The platform started correlating the evidence.", move_to=Status.ATTRIBUTING)
    record_attribution(draft, attribution, detection, platform, corrections)
    record_impact(draft, impact, platform)


def record_replay_again(draft: Draft, incident: Incident, observation: ServiceObservation, platform: Account) -> None:
    """The same failure replayed while its incident is open: one incident, with the indicator recomputed."""
    note = f"Replayed again while {incident.id} is open; no duplicate incident. {_indicator_note(observation)}"
    draft.add(h.INDICATOR_COMPUTED, platform, note, data=indicator_record(observation))


def record_attribution(draft: Draft, attribution: ServiceAttribution, detection: Detection, platform: Account,
                       corrections: Sequence[Correction] = ()) -> None:
    """The platform's cause as a proposal (ATTRIBUTED), or its refusal to name one (NEEDS_REVIEW)."""
    findings = list(attribution.findings)
    lead = findings.index(detection.lead) if detection.lead in findings else None
    data = {
        "findings": [finding_record(finding) for finding in findings],
        "lead": lead,
        "reasoning": reasoning_record(attribution),
    }
    finding = detection.lead
    who = _reader(attribution)
    if finding is not None and finding.verdict == ATTRIBUTED:
        if held_by_a_lesson(draft, data["findings"][lead], attribution.service, corrections, platform, data):
            return
        data.update(decision=PROPOSED, cause=data["findings"][lead]["cause"])
        note = f"{who}: {finding.summary} This is a proposal until a human confirms it."
        draft.add(h.CAUSE_ATTRIBUTED, platform, note, move_to=Status.ATTRIBUTED, data=data)
        return
    reason = finding.review_reason if finding else "No finding explains the failures."
    note = f"{who} declined to name a cause: {reason}"
    if attribution.reasoning_failure:
        note += (
            f" The reasoning step was unavailable ({attribution.reasoning_failure}); "
            "the observations are kept and the incident waits for manual review."
        )
    draft.add(h.CAUSE_DECLINED, platform, note, move_to=Status.NEEDS_REVIEW, data=data)


def _reader(attribution: ServiceAttribution) -> str:
    trace = attribution.reasoning
    if trace.model and not attribution.reasoning_failure:
        return f"Proposed by {trace.model} and checked by the rules"
    return "Read by the rules"


def _indicator_note(observation: ServiceObservation) -> str:
    indicator = observation.indicator
    return (
        f"User-visible error rate {indicator.error_rate * 100:.2f}% ({indicator.user_visible_errors:,} of "
        f"{indicator.user_visible_total:,}), burn rate {observation.burn_rate:.1f}x."
    )


def _title(service: str, lead) -> str:
    if lead is None or lead.mode is None:
        return f"Failures at {service}"
    if lead.pod:
        return f"{lead.mode.title} on pod {lead.pod}"
    if lead.subset:
        return f"{lead.mode.title} on the {lead.subset} subset of {lead.upstream or lead.caller}"
    if lead.upstream:
        return f"{lead.mode.title}: {lead.caller} calling {lead.upstream}"
    return f"{lead.mode.title} at {lead.caller}"
