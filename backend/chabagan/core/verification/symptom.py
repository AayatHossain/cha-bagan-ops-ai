"""Did the symptom go away and stay away? Read with the R8 counter evaluator, after the fix went live.

The symptom is resolved only when the burn rate over a short window stays at or below
the recovery threshold for a whole hold period. Until then it is "holding", and when
the burn is still above the threshold at the end of the data it persists.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from chabagan.core.counter_slo.config import CounterSli, CounterSlos
from chabagan.core.counter_slo.evaluate import burn_by_minute
from chabagan.core.counter_slo.series import MinuteCounts

RESOLVED, HOLDING, PERSISTS, TOO_EARLY, NO_DATA = "resolved", "holding", "persists", "too_early", "no_data"


@dataclass(frozen=True)
class SymptomCheck:
    state: str  # RESOLVED, HOLDING, PERSISTS, TOO_EARLY or NO_DATA
    sli_id: str
    since: datetime  # measured from here: when the fix went live
    window_minutes: int
    hold_minutes: int
    threshold: float
    burn_now: float  # the burn at the end of the data
    worst_burn: float  # the highest burn since the fix
    failed_since: int
    total_since: int
    minutes_measured: int
    minutes_held: int  # how long the burn has stayed at or below the threshold, up to the end of the data

    def record(self) -> dict:
        return {**asdict(self), "since": self.since.isoformat()}


def check_symptom(sli: CounterSli, counts: MinuteCounts, slos: CounterSlos, start: datetime, step_seconds: int,
                  since: datetime, window: timedelta, hold: timedelta, threshold: float) -> SymptomCheck:
    burns = burn_by_minute(sli, counts, slos, step_seconds, window)
    first = max(0, -(-int((since - start).total_seconds()) // step_seconds))  # the first whole minute after the fix
    after = range(first, len(burns))
    held = _trailing_good(burns, counts.missing, after, threshold)
    hold_minutes = int(hold.total_seconds() // step_seconds)
    measured = [burns[minute] for minute in after]
    if not measured:
        state = TOO_EARLY
    elif counts.missing[-1]:
        state = NO_DATA  # a scrape gap is neither a failure nor a recovery
    elif held == 0:
        state = PERSISTS
    else:
        state = RESOLVED if held >= hold_minutes else HOLDING
    return SymptomCheck(
        state=state, sli_id=sli.id, since=since, window_minutes=int(window.total_seconds() // step_seconds),
        hold_minutes=hold_minutes, threshold=threshold, burn_now=round(burns[-1], 2) if burns else 0.0,
        worst_burn=round(max(measured, default=0.0), 2), failed_since=int(sum(counts.bad[minute] for minute in after)),
        total_since=int(sum(counts.total[minute] for minute in after)), minutes_measured=len(measured), minutes_held=held,
    )


def _trailing_good(burns, missing, minutes: range, threshold: float) -> int:
    """Minutes at the end of the data with the burn at or below the threshold. A minute with no data never counts as good."""
    held = 0
    for minute in reversed(minutes):
        if missing[minute] or burns[minute] > threshold:
            break
        held += 1
    return held
