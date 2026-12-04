"""The two facts together, and what they mean for the next step (statement R12).

    cause removed, symptom resolved   the incident recovered
    cause removed, symptom holding    wait: the hold period is not over yet
    cause removed, symptom persists   something else keeps it failing (a metastable failure);
                                      undoing the change again would be a loop
    cause not removed                 the fix has not taken effect
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from chabagan.core.counter_attribution.catalog import MECHANISMS
from chabagan.core.model import CounterSeries
from chabagan.core.verification.removal import CauseRemoval
from chabagan.core.verification.symptom import NO_DATA, PERSISTS, RESOLVED, SymptomCheck

RECOVERED, WAIT_FOR_HOLD, METASTABLE, CAUSE_PRESENT = "recovered", "wait_for_hold", "metastable", "cause_present"


@dataclass(frozen=True)
class TwoPartCheck:
    removal: CauseRemoval
    symptom: SymptomCheck
    verdict: str
    summary: str
    mechanism_after_fix: tuple[dict, ...]  # the counters the cause drove, and how much each rose after the fix

    @property
    def symptom_persists_after_removal(self) -> bool:
        return self.verdict == METASTABLE


def combine(removal: CauseRemoval, symptom: SymptomCheck, series: Sequence[CounterSeries], start: datetime, step_seconds: int) -> TwoPartCheck:
    mechanism = tuple(_mechanism_after(removal, series, symptom.since, start, step_seconds))
    if not removal.removed:
        verdict = CAUSE_PRESENT
    elif symptom.state == RESOLVED:
        verdict = RECOVERED
    elif symptom.state == PERSISTS:
        verdict = METASTABLE
    else:
        verdict = WAIT_FOR_HOLD
    return TwoPartCheck(removal, symptom, verdict, _summary(verdict, removal, symptom, mechanism), mechanism)


def _summary(verdict: str, removal: CauseRemoval, symptom: SymptomCheck, mechanism: tuple[dict, ...]) -> str:
    measured = (f"{symptom.failed_since:,} of {symptom.total_since:,} requests failed in the {symptom.minutes_measured} minutes "
                f"since; the {symptom.window_minutes}-minute burn is {symptom.burn_now:.1f}x now (recovered at or below {symptom.threshold:g}x)")
    if verdict == CAUSE_PRESENT:
        return f"Cause not removed. {removal.note}"
    removed = f"Cause removed: {removal.by} put back what {removal.cause} set, live since {removal.synced_by}."
    if verdict == RECOVERED:
        return f"{removed} Symptom resolved: the burn stayed at or below {symptom.threshold:g}x for {symptom.minutes_held} minutes (hold {symptom.hold_minutes})."
    if symptom.state == NO_DATA:
        return f"{removed} Symptom not known: the latest minutes have no data (a scrape gap), so the recovery cannot be confirmed."
    if verdict == WAIT_FOR_HOLD:
        return (f"{removed} Symptom not confirmed yet: the burn has been low for {symptom.minutes_held} of the "
                f"{symptom.hold_minutes} minutes the hold period needs.")
    flat = [item["counter"] for item in mechanism if item["after_fix"] == 0]
    stopped = f" The mechanism the change drove stopped ({', '.join(flat)} rose by 0)." if flat else ""
    return (f"{removed} Symptom persists: {measured}.{stopped} The failures sustain themselves: a metastable failure, "
            f"such as retries that keep the upstream overloaded. Undoing the change again would change nothing.")


def _mechanism_after(removal: CauseRemoval, series: Sequence[CounterSeries], since: datetime, start: datetime, step_seconds: int):
    """For each counter tied to a field the cause set: how much it rose after the fix went live."""
    first = max(0, int((since - start).total_seconds() // step_seconds))
    names = {item.counter for item in MECHANISMS for field in removal.fields if field["field"].endswith(item.field)}
    for name in sorted(names):
        rose = sum(_rise(item.values[first:]) for item in series if item.name == name and item.kind == "counter")
        found = any(item.name == name for item in series)
        if found:
            yield {"counter": name, "after_fix": int(rose)}


def _rise(values) -> float:
    present = [value for value in values if value is not None]
    return sum(max(0.0, later - earlier) for earlier, later in zip(present, present[1:]))
