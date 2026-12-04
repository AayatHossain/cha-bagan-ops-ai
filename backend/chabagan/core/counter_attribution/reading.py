"""What the counters, logs and traces show during the incident window."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from chabagan.core.counter_attribution.catalog import EJECTIONS, MECHANISMS
from chabagan.core.counter_slo.series import increases
from chabagan.core.model import CounterSeries, LogLine, TraceSpan

REQUESTS = "istio_requests_total"


@dataclass(frozen=True)
class FailureClass:
    """One kind of failed request: who reported it, between which services, with which code and flag."""

    series_id: str
    reporter: str  # source, destination or waypoint
    caller: str | None
    upstream: str | None
    code: str
    flag: str
    count: float


@dataclass(frozen=True)
class CounterReading:
    name: str
    series_ids: tuple[str, ...]
    during: float  # increase inside the incident window
    before: float  # increase in a window of the same length just before it
    collected: bool  # False when the proxy does not export this counter at all
    level: float | None = None  # gauges: the value at the end

    @property
    def rising(self) -> bool:
        if self.level is not None:
            return self.level > 0
        return self.during > max(self.before * 2, 0) and self.during > 0


def window_indexes(start: datetime, step: int, onset: datetime, end: datetime) -> tuple[int, int]:
    first = int((onset - start).total_seconds() // step)
    last = int((end - start).total_seconds() // step)
    return max(0, first), last


def failure_classes(series: Sequence[CounterSeries], first: int, last: int) -> list[FailureClass]:
    found = []
    for item in series:
        code = item.labels.get("response_code", "")
        if item.name != REQUESTS or not (code.startswith("5") or code == "429"):
            continue
        count = _increase(item, first, last)
        background = _increase(item, max(0, 2 * first - last), first)  # the same length just before
        if count > 0 and count > 2 * background:  # a steady background of errors is not this incident
            found.append(FailureClass(
                series_id=item.id,
                reporter=item.labels.get("reporter", "unknown"),
                caller=item.labels.get("source_workload"),
                upstream=item.labels.get("destination_service"),
                code=code,
                flag=item.labels.get("response_flags", "-"),
                count=count,
            ))
    return sorted(found, key=lambda failure: -failure.count)


def counter_readings(series: Sequence[CounterSeries], first: int, last: int, stats_matcher: Sequence[str]) -> dict[str, CounterReading]:
    """Every mechanism counter: whether it rose, stayed flat, or is not collected by this proxy at all."""
    readings = {}
    for name in {mechanism.counter for mechanism in MECHANISMS}:
        matching = [item for item in series if item.name == name]
        if not matching:
            readings[name] = CounterReading(name, (), 0, 0, collected=_exported(name, stats_matcher))
            continue
        size = last - first
        during = sum(_increase(item, first, last) for item in matching)
        before = sum(_increase(item, max(0, first - size), first) for item in matching)
        level = max((item.values[last - 1] or 0) for item in matching) if name == EJECTIONS else None
        readings[name] = CounterReading(name, tuple(item.id for item in matching), during, before, True, level)
    return readings


def orphan_client_spans(spans: Sequence[TraceSpan], upstream: str) -> list[TraceSpan]:
    """CLIENT calls to the upstream that failed and have no SERVER span there: the request never arrived."""
    servers = {span.trace_id for span in spans if span.span_kind == "SERVER" and span.service == upstream}
    return [
        span for span in spans
        if span.span_kind == "CLIENT" and span.attributes.get("server.address") == upstream
        and span.failed and span.trace_id not in servers
    ]


def failing_logs(logs: Sequence[LogLine], since: datetime) -> list[LogLine]:
    return [line for line in logs if line.timestamp >= since - timedelta(minutes=1) and line.level.upper() in ("WARN", "ERROR", "FATAL")]


def slow_spans(spans: Sequence[TraceSpan], upstream: str, threshold_ms: float) -> list[TraceSpan]:
    return [span for span in spans if span.service == upstream and span.span_kind == "SERVER"
            and float(span.attributes.get("duration_ms", 0)) >= threshold_ms]


def _increase(item: CounterSeries, first: int, last: int) -> float:
    steps, _resets = increases(item.values[max(0, first - 1):last])
    return sum(step or 0.0 for step in steps)


def _exported(name: str, matcher: Sequence[str]) -> bool:
    """Whether the proxy's stats matcher lets this counter through. No matcher stated: assume it does."""
    return not matcher or any(re.search(pattern, name) for pattern in matcher)
