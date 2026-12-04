"""The metric path (R1, Appendix A.3): the indicator read from the labelled counters alone.

The request rows are one way to the indicator. The edge's counters are a
second, independent way: "A platform that can only read one of the two paths
is not finished." This module never looks at a request row. Each exclusion
rule says how its requests show up in the counters:

- a label on the edge counters, such as rollout="canary" or status="429";
- attempts the edge never counted, such as the mesh's retries, read from a
  counter of their own.

The result is set beside the request path, figure by figure, and any
difference is flagged.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.exclusions import CounterMatch, ExclusionRule
from chabagan.core.indicator import ExclusionEffect, Indicator
from chabagan.core.model import MetricSeries
from chabagan.core.slo_config import MetricPathConfig, ServiceSlo


@dataclass(frozen=True)
class Reading:
    """A figure read from the counters, with the series it came from."""

    value: float
    series_ids: tuple[str, ...]


@dataclass(frozen=True)
class RuleReading:
    """What one exclusion rule matches on the metric path."""

    rule: ExclusionRule
    requests: Reading
    errors: Reading
    adds_attempts: bool  # True: these attempts are not inside the edge counters
    note: str | None  # why the reading is empty or assumed, said plainly


@dataclass(frozen=True)
class Figure:
    """One figure from both paths, side by side."""

    name: str
    from_requests: float
    from_counters: float
    series_ids: tuple[str, ...]

    @property
    def agrees(self) -> bool:
        return round(self.from_requests, 6) == round(self.from_counters, 6)


@dataclass(frozen=True)
class MetricPath:
    indicator: Indicator  # the same record the request path produces, built from counters only
    edge_requests: Reading
    edge_errors: Reading
    rules: tuple[RuleReading, ...]
    figures: tuple[Figure, ...]
    notes: tuple[str, ...]

    @property
    def agrees(self) -> bool:
        return all(figure.agrees for figure in self.figures)


def read_metric_path(
    slo: ServiceSlo,
    rules: Sequence[ExclusionRule],
    config: MetricPathConfig,
    series: Sequence[MetricSeries],
    from_requests: Indicator,
) -> MetricPath | None:
    """The indicator from the counters, compared with the request path. None when no edge counter names the service."""
    requests = _edge_series(series, config.requests_counter, slo, config)
    errors = _edge_series(series, config.errors_counter, slo, config)
    if not requests:
        return None

    edge_requests, edge_errors = _total(requests), _total(errors)
    readings = tuple(_rule_reading(rule, requests, errors, series, slo, config) for rule in rules)
    indicator = _indicator(edge_requests, edge_errors, readings)
    return MetricPath(
        indicator=indicator,
        edge_requests=edge_requests,
        edge_errors=edge_errors,
        rules=readings,
        figures=_figures(from_requests, indicator, edge_requests, edge_errors, readings),
        notes=tuple(_notes(readings, from_requests)),
    )


def _edge_series(
    series: Sequence[MetricSeries], name: str, slo: ServiceSlo, config: MetricPathConfig
) -> list[MetricSeries]:
    """The edge counter for one service. A series counted somewhere other than the measuring point is left out."""
    return [
        item
        for item in series
        if item.name == name
        and item.labels.get(config.service_label) == slo.service
        and item.labels.get(config.measured_at_label, slo.measured_at) == slo.measured_at
    ]


def _total(series: Sequence[MetricSeries]) -> Reading:
    """Add up a counter without counting a breakdown twice.

    B stores the total and also the same total split by rollout. A series is
    a breakdown when another series of the counter has fewer labels that it
    also carries; only the coarsest series are added.
    """
    coarsest = [item for item in series if not any(_finer(item, other) for other in series)]
    return Reading(sum(item.value for item in coarsest), tuple(item.id for item in coarsest))


def _finer(item: MetricSeries, other: MetricSeries) -> bool:
    mine, theirs = set(item.labels.items()), set(other.labels.items())
    return theirs < mine


def _rule_reading(
    rule: ExclusionRule,
    requests: Sequence[MetricSeries],
    errors: Sequence[MetricSeries],
    series: Sequence[MetricSeries],
    slo: ServiceSlo,
    config: MetricPathConfig,
) -> RuleReading:
    counters = rule.counters
    if counters is None:
        empty = Reading(0, ())
        return RuleReading(rule, empty, empty, False, "this rule has no counter mapping in the configuration")
    if counters.extra_attempts:
        return _extra_attempts(rule, counters, series, slo, config)
    return _labelled(rule, counters, requests, errors)


def _labelled(
    rule: ExclusionRule, counters: CounterMatch, requests: Sequence[MetricSeries], errors: Sequence[MetricSeries]
) -> RuleReading:
    """The part of the edge counters that carries the rule's labels."""
    matched_requests = [item for item in requests if _carries(item, counters)]
    matched_errors = [item for item in errors if _carries(item, counters)]
    error_reading = _total(matched_errors)
    if matched_requests:
        return RuleReading(rule, _total(matched_requests), error_reading, False, None)
    if matched_errors:
        # A label found only on the error counter, such as status="429",
        # marks requests that all failed: each one is counted there.
        note = f"the request counter is not split by {counters.describe()}, so every matched request is one of its errors"
        return RuleReading(rule, error_reading, error_reading, False, note)
    empty = Reading(0, ())
    return RuleReading(rule, empty, empty, False, f"no edge counter carries {counters.describe()}")


def _extra_attempts(
    rule: ExclusionRule,
    counters: CounterMatch,
    series: Sequence[MetricSeries],
    slo: ServiceSlo,
    config: MetricPathConfig,
) -> RuleReading:
    """Attempts the edge never counted, such as retries sent by the caller's sidecar."""

    def read(name: str | None) -> Reading:
        found = [item for item in series if item.name == name and item.labels.get(config.workload_label) == slo.service]
        return _total(found)

    attempts = read(counters.extra_attempts)
    successes = read(counters.extra_successes)
    failed = Reading(attempts.value - successes.value, attempts.series_ids + successes.series_ids)
    note = None if attempts.series_ids else f"no {counters.extra_attempts} counter is stored for {slo.service}"
    return RuleReading(rule, attempts, failed, True, note)


def _carries(item: MetricSeries, counters: CounterMatch) -> bool:
    return all(item.labels.get(name) == value for name, value in counters.labels)


def _indicator(edge_requests: Reading, edge_errors: Reading, readings: Sequence[RuleReading]) -> Indicator:
    """Build the same record as the request path, from counters only."""
    enabled = {reading.rule.id for reading in readings if reading.rule.enabled}

    def kept_when(active: set[str]) -> tuple[float, float]:
        total, failed = edge_requests.value, edge_errors.value
        for reading in readings:
            excluded = reading.rule.id in active
            if reading.adds_attempts and not excluded:
                total, failed = total + reading.requests.value, failed + reading.errors.value
            elif not reading.adds_attempts and excluded:
                total, failed = total - reading.requests.value, failed - reading.errors.value
        return total, failed

    effects = []
    for reading in readings:
        rule = reading.rule
        without = kept_when(enabled - {rule.id}) if rule.enabled else None
        effects.append(
            ExclusionEffect(
                rule_id=rule.id,
                enabled=rule.enabled,
                description=rule.counters.describe() if rule.counters else "not mapped to a counter",
                matched=int(reading.requests.value),
                matched_errors=int(reading.errors.value),
                error_rate_without=_ratio(without[1], without[0]) if without else None,
            )
        )

    extra = [reading for reading in readings if reading.adds_attempts]
    visible_total, visible_errors = kept_when(enabled)
    return Indicator(
        total_requests=int(edge_requests.value + sum(reading.requests.value for reading in extra)),
        raw_errors=int(edge_errors.value + sum(reading.errors.value for reading in extra)),
        user_visible_total=int(visible_total),
        user_visible_errors=int(visible_errors),
        exclusions=tuple(effects),
    )


def _figures(
    from_requests: Indicator,
    from_counters: Indicator,
    edge_requests: Reading,
    edge_errors: Reading,
    readings: Sequence[RuleReading],
) -> tuple[Figure, ...]:
    extra_ids = tuple(item for reading in readings if reading.adds_attempts for item in reading.requests.series_ids)
    figures = [
        Figure("requests, every attempt", from_requests.total_requests, from_counters.total_requests, edge_requests.series_ids + extra_ids),
        Figure("failed attempts", from_requests.raw_errors, from_counters.raw_errors, edge_errors.series_ids + extra_ids),
        Figure("user-visible requests", from_requests.user_visible_total, from_counters.user_visible_total, edge_requests.series_ids),
        Figure("user-visible errors", from_requests.user_visible_errors, from_counters.user_visible_errors, edge_errors.series_ids),
    ]
    by_rule = {effect.rule_id: effect for effect in from_requests.exclusions}
    for reading in readings:
        counted = by_rule.get(reading.rule.id)
        if counted is not None:
            ids = reading.requests.series_ids + reading.errors.series_ids
            figures.append(Figure(f"removed by {reading.rule.id}", counted.matched, reading.requests.value, tuple(dict.fromkeys(ids))))
    return tuple(figures)


def _notes(readings: Sequence[RuleReading], from_requests: Indicator) -> list[str]:
    """What the reader should know. A missing counter matters only when the request rows say the rule removed something."""
    removed = {effect.rule_id: effect.matched for effect in from_requests.exclusions}
    notes = [
        f"{reading.rule.id}: {reading.note}"
        for reading in readings
        if reading.note and (reading.requests.value or removed.get(reading.rule.id))
    ]
    labelled = [r for r in readings if r.rule.enabled and not r.adds_attempts and r.requests.value]
    if len(labelled) > 1:
        names = " and ".join(reading.rule.id for reading in labelled)
        notes.append(
            f"{names} are both subtracted from the edge counters. No series carries both labels, "
            "so a request matching both would be subtracted twice."
        )
    return notes


def _ratio(part: float, whole: float) -> float:
    return part / whole if whole else 0.0
