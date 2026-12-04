"""From cumulative counters to how many requests (and failures) each minute saw.

A counter that drops has restarted from zero (a pod restart): its new value is
the minute's increase, never a negative one. A missing point (a scrape gap) is
no data, not zero; the first point after a gap carries the increase across it.
"""
import re
from dataclasses import dataclass

from chabagan.core.counter_slo.config import AVAILABILITY, CounterSli, SeriesMatch
from chabagan.core.model import CounterSeries


@dataclass(frozen=True)
class MinuteCounts:
    """One SLO's requests and failures, minute by minute."""

    label: str | None  # the value of per_label, when the SLO is split (for example a merchant)
    total: tuple[float, ...]
    bad: tuple[float, ...]
    missing: tuple[bool, ...]  # no series reported this minute: a scrape gap
    resets: int  # counter restarts handled
    series_ids: tuple[str, ...]  # the series it was read from


def increases(values: tuple[float | None, ...]) -> tuple[list[float | None], int]:
    out: list[float | None] = []
    previous, resets = None, 0
    for value in values:
        if value is None:
            out.append(None)
            continue
        if previous is None:
            out.append(0.0)
        elif value >= previous:
            out.append(value - previous)
        else:
            out.append(value)  # the counter restarted from zero
            resets += 1
        previous = value
    return out, resets


def counts_for(sli: CounterSli, all_series: list[CounterSeries]) -> list[MinuteCounts]:
    """The SLO's minute counts; one entry per label value when it is split with per_label."""
    if sli.kind == AVAILABILITY:
        chosen = [(item, rule) for item in all_series for rule in sli.series if _chosen(item, rule, sli)]
        groups: dict[str | None, list] = {}
        for item, rule in chosen:
            groups.setdefault(item.labels.get(sli.per_label) if sli.per_label else None, []).append((item, rule))
        return [_availability(label, members, sli) for label, members in sorted(groups.items(), key=lambda pair: str(pair[0]))]
    found = _latency(sli, all_series)
    return [found] if found else []


def _chosen(item: CounterSeries, rule: SeriesMatch, sli: CounterSli) -> bool:
    if not rule.selects(item.name, dict(item.labels)):
        return False
    return not any(label in item.labels and label not in rule.match for label in sli.skip_breakdowns)


def _availability(label: str | None, members: list, sli: CounterSli) -> MinuteCounts:
    pattern = re.compile(sli.bad_pattern)
    length = len(members[0][0].values)
    total, bad, reported, resets = [0.0] * length, [0.0] * length, [False] * length, 0
    for item, rule in members:
        steps, restarted = increases(item.values)
        resets += restarted
        failing = bool(pattern.search(item.labels.get(sli.bad_label, "")))
        if rule.only_bad and not failing:
            continue
        for minute, step in enumerate(steps):
            if step is None:
                continue
            reported[minute] = True
            total[minute] += step
            if failing:
                bad[minute] += step
    return MinuteCounts(label, tuple(total), tuple(bad), tuple(not seen for seen in reported), resets,
                        tuple(item.id for item, _rule in members))


def _latency(sli: CounterSli, all_series: list[CounterSeries]) -> MinuteCounts | None:
    bucket = next((item for item in all_series if sli.bucket.selects(item.name, dict(item.labels))), None)
    count = next((item for item in all_series if sli.count.selects(item.name, dict(item.labels))), None)
    if bucket is None or count is None:
        return None  # this dataset does not record the histogram
    fast, resets_fast = increases(bucket.values)
    every, resets_all = increases(count.values)
    total = tuple(step or 0.0 for step in every)
    bad = tuple(max(0.0, (step or 0.0) - (good or 0.0)) for step, good in zip(every, fast))
    missing = tuple(step is None for step in every)
    return MinuteCounts(None, total, bad, missing, resets_fast + resets_all, (bucket.id, count.id))
