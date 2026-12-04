"""Judge each counter SLO minute by minute over the whole 72 hours (statement R8).

For every minute: the burn rate over each tier's long and short windows, the
early warning, and whether the minute had data at all. Where a tier fires,
and for how long, is kept as a timeline of alerts, so it shows when an alert
fired and when it cleared, not only the state at the end.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from chabagan.core.counter_slo.config import TIMESLICES, CounterSli, CounterSlos, Window
from chabagan.core.counter_slo.series import MinuteCounts, counts_for
from chabagan.core.model import CounterSeries
from chabagan.core.slo_config import BurnTier

NO_DATA, WARNING = "no-data", "warning"


@dataclass(frozen=True)
class Alert:
    name: str  # "tier 1" … "tier 4", WARNING or NO_DATA
    action: str  # page, ticket, warn or no-data
    start: datetime
    end: datetime | None  # None: still firing when the data ends


@dataclass(frozen=True)
class SloResult:
    sli_id: str
    label: str | None
    kind: str
    objective: float
    budgeting: str
    total: float
    bad: float
    error_rate: float
    budget_consumed: float  # of the budget the whole period allows
    status: str  # page, ticket, warning, ok or no-data, at the end of the data
    burn_now: dict[str, float]  # tier name -> long-window burn at the end
    alerts: list[Alert] = field(default_factory=list)
    onset: datetime | None = None  # when the latest fast burn began (5-minute window at the warning factor)
    burn_starts: tuple[datetime, ...] = ()  # when each fast burn began, oldest first
    guarded_minutes: int = 0  # minutes a tier would have fired on too little traffic
    resets: int = 0
    series_ids: tuple[str, ...] = ()


def evaluate(slos: CounterSlos, ladder: tuple[BurnTier, ...], series: list[CounterSeries], start: datetime, step_seconds: int) -> list[SloResult]:
    results = []
    for sli in slos.slis:
        for counts in counts_for(sli, series):
            results.append(_evaluate_one(sli, counts, slos, ladder, start, step_seconds))
    return results


def _evaluate_one(sli: CounterSli, counts: MinuteCounts, slos: CounterSlos, ladder, start: datetime, step: int) -> SloResult:
    judged_bad, judged_total = _budgeted(counts, slos)
    bad_sums, total_sums, request_sums = _prefix(judged_bad), _prefix(judged_total), _prefix(counts.total)
    minutes = len(counts.total)
    at = lambda index: start + timedelta(seconds=step * index)  # noqa: E731 - the time of one minute
    windows = [(f"tier {tier.tier}", tier.action, Window(tier.long_window, tier.short_window, tier.factor)) for tier in ladder]
    if slos.early_warning:
        windows.append((WARNING, "warn", slos.early_warning))

    alerts, guarded, burn_now = [], 0, {}
    for name, action, window in windows:
        long_size, short_size = _minutes(window.long, step), _minutes(window.short, step)
        firing = []
        for minute in range(minutes):
            long_burn = _burn(bad_sums, total_sums, minute, long_size, sli)
            short_burn = _burn(bad_sums, total_sums, minute, short_size, sli)
            burning = long_burn >= window.factor and short_burn >= window.factor
            # The low-traffic guard: both windows must hold enough requests to judge.
            enough = min(_sum(request_sums, minute, long_size), _sum(request_sums, minute, short_size)) >= slos.min_requests_per_window
            if burning and not enough:
                guarded += 1
            firing.append(burning and enough and not counts.missing[minute])
        burn_now[name] = round(_burn(bad_sums, total_sums, minutes - 1, long_size, sli), 2)
        alerts += [Alert(name, action, at(first), None if last == minutes else at(last)) for first, last in _runs(firing)]
    alerts += [Alert(NO_DATA, NO_DATA, at(first), None if last == minutes else at(last)) for first, last in _runs(list(counts.missing))]

    total, bad = sum(counts.total), sum(counts.bad)
    return SloResult(
        sli_id=sli.id,
        label=counts.label,
        kind=sli.kind,
        objective=sli.objective,
        budgeting=slos.budgeting_method,
        total=total,
        bad=bad,
        error_rate=bad / total if total else 0.0,
        budget_consumed=_consumed(judged_bad, judged_total, sli),
        status=_status(alerts),
        burn_now=burn_now,
        alerts=sorted(alerts, key=lambda alert: alert.start),
        onset=(_burn_starts(bad_sums, total_sums, sli, slos, step, at) or [None])[-1],
        burn_starts=tuple(_burn_starts(bad_sums, total_sums, sli, slos, step, at)),
        guarded_minutes=guarded,
        resets=counts.resets,
        series_ids=counts.series_ids,
    )


def burn_by_minute(sli: CounterSli, counts: MinuteCounts, slos: CounterSlos, step_seconds: int, window: timedelta) -> list[float]:
    """The burn rate over one window at every minute: the same calculation the alert tiers use."""
    judged_bad, judged_total = _budgeted(counts, slos)
    bad_sums, total_sums = _prefix(judged_bad), _prefix(judged_total)
    size = _minutes(window, step_seconds)
    return [_burn(bad_sums, total_sums, minute, size, sli) for minute in range(len(counts.total))]


def _budgeted(counts: MinuteCounts, slos: CounterSlos) -> tuple[list[float], list[float]]:
    """Occurrences count requests. Timeslices count minutes: a minute is bad when too many of its requests failed."""
    if slos.budgeting_method != TIMESLICES:
        return list(counts.bad), list(counts.total)
    bad = [1.0 if total and failed / total > 1 - slos.timeslice_good_ratio else 0.0 for failed, total in zip(counts.bad, counts.total)]
    return bad, [1.0 if total else 0.0 for total in counts.total]


def _prefix(values) -> list[float]:
    sums = [0.0]
    for value in values:
        sums.append(sums[-1] + value)
    return sums


def _sum(sums: list[float], minute: int, size: int) -> float:
    return sums[minute + 1] - sums[max(0, minute + 1 - size)]


def _burn(bad_sums, total_sums, minute: int, size: int, sli: CounterSli) -> float:
    total = _sum(total_sums, minute, size)
    return (_sum(bad_sums, minute, size) / total) / sli.allowed_error_rate if total else 0.0


def _minutes(length: timedelta, step: int) -> int:
    return max(1, int(length.total_seconds() // step))


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    """Each stretch of True as (first index, index after the last)."""
    runs, start = [], None
    for index, flag in enumerate(flags):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(flags)))
    return runs


def _consumed(bad, total, sli: CounterSli) -> float:
    allowed = sum(total) * sli.allowed_error_rate
    return sum(bad) / allowed if allowed else 0.0


def _status(alerts: list[Alert]) -> str:
    active = {alert.action for alert in alerts if alert.end is None}
    for status in ("page", "ticket", "warn", NO_DATA):
        if status in active:
            return "warning" if status == "warn" else status
    return "ok"


def _burn_starts(bad_sums, total_sums, sli: CounterSli, slos: CounterSlos, step: int, at) -> list:
    """The first minute of each stretch in which the 5-minute burn reached the warning factor."""
    if not slos.early_warning:
        return []
    size = _minutes(slos.early_warning.short, step)
    burning = [_burn(bad_sums, total_sums, minute, size, sli) >= slos.early_warning.factor for minute in range(len(bad_sums) - 1)]
    return [at(first) for first, _last in _runs(burning)]
