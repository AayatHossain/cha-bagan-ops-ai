"""Opening an incident from Part II data: the same history events as Part I, built from the counters."""
from typing import Sequence

from chabagan.core.counter_attribution.analyse import ATTRIBUTED, CounterAnalysis
from chabagan.core.counter_attribution.incident import CounterDetection
from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.incident import PROPOSED
from chabagan.core.incidents.lessons import held_by_a_lesson
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.learning.corrections import Correction
from chabagan.core.model import Dataset
from chabagan.core.roles import Account

READER = {"reasoner": "counter rules", "model": None, "failure": None}


def open_counter_incident(
    draft: Draft,
    dataset: Dataset,
    detection: CounterDetection,
    analysis: CounterAnalysis,
    records: dict,
    platform: Account,
    recurrence_of: str | None,
    corrections: Sequence[Correction] = (),
) -> None:
    """records holds indicator, finding and impact, already built from the analysis."""
    data = {
        "dataset_id": dataset.id,
        "service": detection.service,
        "title": _title(analysis, detection.service),
        "telemetry_time": dataset.window_end.isoformat(),
        "notify": detection.notify,
        "reason": detection.reason,
        "recurrence_of": recurrence_of,
        "onset": detection.onset.isoformat() if detection.onset else None,  # when the failures began; the analysis reads from here
    }
    draft.add(h.INCIDENT_DETECTED, platform, f"{detection.reason} Notification: {detection.notify}.", move_to=Status.DETECTED, data=data)
    indicator = records["indicator"]
    draft.add(h.INDICATOR_COMPUTED, platform,
              f"Read from the counters: {indicator['error_rate'] * 100:.3f}% bad over 72 hours, burn {indicator['burn_rate']:.1f}x now.",
              data=indicator)
    draft.add(h.STATUS_CHANGED, platform, "The platform started correlating the evidence from four change sources.", move_to=Status.ATTRIBUTING)
    for flag in analysis.injections:
        draft.add(h.INJECTION_FLAGGED, platform,
                  f"Text in {flag['record_id']} tries to instruct the agent; it is treated as data and not followed: \"{flag['excerpt']}\"",
                  data=flag)
    _attribute(draft, analysis, records["finding"], detection.service, platform, corrections)
    impact = records["impact"]
    draft.add(h.SEVERITY_CHANGED, platform, f"Severity {impact['severity']}: {impact['reason']}", data=impact)


def _attribute(draft: Draft, analysis: CounterAnalysis, finding: dict, service: str, platform: Account,
               corrections: Sequence[Correction]) -> None:
    data = {"findings": [finding], "lead": 0, "reasoning": READER}
    if analysis.verdict == ATTRIBUTED:
        if held_by_a_lesson(draft, finding, service, corrections, platform, data):
            return
        data.update(decision=PROPOSED, cause=finding["cause"])
        note = f"Read by the rules over four change sources: {analysis.summary} {analysis.discriminator or ''} This is a proposal until a human confirms it."
        draft.add(h.CAUSE_ATTRIBUTED, platform, note, move_to=Status.ATTRIBUTED, data=data)
        return
    draft.add(h.CAUSE_DECLINED, platform, f"Read by the rules over four change sources; no cause named: {analysis.summary}",
              move_to=Status.NEEDS_REVIEW, data=data)


def _title(analysis: CounterAnalysis, service: str) -> str:
    if analysis.upstream:
        return f"{analysis.title}: {analysis.caller or service} calling {analysis.upstream}"
    return f"{analysis.title} at {service}"
