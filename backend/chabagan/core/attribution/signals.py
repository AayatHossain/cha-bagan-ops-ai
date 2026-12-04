"""Failure signals: every metric, log line and trace span that shows a failure mode.

Each record is read for what it says (a response flag, a status code, a
message, a counter), never for its id or for the name of a service.
"""
from collections import Counter as Tally
from dataclasses import dataclass
from typing import Iterable, Sequence

from chabagan.core.attribution.failure_modes import (
    ABOVE_ZERO,
    AT_ZERO,
    UPSTREAM_ERROR,
    FailureMode,
    counter_for,
    mode_for_flag,
    mode_for_status,
    mode_for_text,
)
from chabagan.core.model import LogLine, MetricSeries, TraceSpan, envoy_upstream

METRIC, LOG, SPAN = "metric", "log", "span"

_ERROR_LEVELS = ("warn", "warning", "error", "fatal", "critical")


@dataclass(frozen=True)
class Signal:
    mode: FailureMode
    kind: str  # METRIC, LOG or SPAN
    record_id: str
    shows: str  # what this record says, in words
    caller: str | None = None  # the service that saw the failure
    upstream: str | None = None  # the service it was calling
    subset: str | None = None  # for example "canary"
    pod: str | None = None
    counted: float | None = None  # for a counter of requests: its value
    distinguishing: bool = False
    cited_as: str | None = None  # the reasoner's own words about this record, when it cited it


@dataclass(frozen=True)
class SignalGroup:
    """All signals of one failure mode on one subset: the raw material of a finding."""

    mode: FailureMode
    subset: str | None
    signals: tuple[Signal, ...]

    @property
    def caller(self) -> str | None:
        return _most_common(signal.caller for signal in self.signals)

    @property
    def upstream(self) -> str | None:
        return _most_common(signal.upstream for signal in self.signals)

    @property
    def pod(self) -> str | None:
        return _most_common(signal.pod for signal in self.signals)

    def of_kind(self, kind: str) -> tuple[Signal, ...]:
        return tuple(signal for signal in self.signals if signal.kind == kind)


def is_error_level(line: LogLine) -> bool:
    return line.level.lower() in _ERROR_LEVELS


def collect_signals(
    metrics: Sequence[MetricSeries], logs: Sequence[LogLine], spans: Sequence[TraceSpan]
) -> list[Signal]:
    return [*_from_metrics(metrics), *_from_logs(logs), *_from_spans(spans)]


def group_signals(signals: Iterable[Signal]) -> list[SignalGroup]:
    """One group per failure mode and subset, in the order the modes were first seen."""
    grouped: dict[tuple[str, str | None], list[Signal]] = {}
    for signal in signals:
        grouped.setdefault((signal.mode.id, signal.subset), []).append(signal)
    return _merge_unlabelled_subsets(
        [SignalGroup(mode=members[0].mode, subset=subset, signals=tuple(members)) for (_, subset), members in grouped.items()]
    )


def _merge_unlabelled_subsets(groups: list[SignalGroup]) -> list[SignalGroup]:
    """A counter rarely carries the subset label. When a mode was seen on exactly
    one subset, its unlabelled signals describe that same failure."""
    merged = []
    for group in groups:
        named = [other for other in groups if other.mode is group.mode and other.subset]
        if group.subset is None and len(named) == 1:
            continue  # folded into the named group below
        if group.subset and len(named) == 1:
            unlabelled = [s for other in groups if other.mode is group.mode and other.subset is None for s in other.signals]
            group = SignalGroup(mode=group.mode, subset=group.subset, signals=group.signals + tuple(unlabelled))
        merged.append(group)
    return merged


def _from_metrics(metrics: Sequence[MetricSeries]) -> list[Signal]:
    signals = []
    for series in metrics:
        labels = series.labels
        found = counter_for(series.name)
        if found:
            mode, counter = found
            fired = (counter.fires == ABOVE_ZERO and series.value > 0) or (counter.fires == AT_ZERO and series.value == 0)
            if not fired:
                continue
            shows, counts, distinguishing = counter.shows, counter.counts_requests, counter.distinguishing
        else:
            # A request counter split by response flag or status code names the mode in its labels.
            mode = mode_for_flag(labels.get("response_flags")) or mode_for_status(labels.get("status"))
            if mode is None or series.value <= 0:
                continue
            shows, counts, distinguishing = "counts the requests that ended this way", True, False
        signals.append(
            Signal(
                mode=mode,
                kind=METRIC,
                record_id=series.id,
                shows=f"{series.name} = {series.value:,g}: {shows}",
                caller=labels.get("workload") or labels.get("source_workload") or labels.get("source"),
                upstream=envoy_upstream(labels.get("cluster")) or labels.get("destination_service"),
                subset=labels.get("subset"),
                pod=labels.get("pod"),
                counted=series.value if counts else None,
                distinguishing=distinguishing,
            )
        )
    return signals


def _from_logs(logs: Sequence[LogLine]) -> list[Signal]:
    signals = []
    for line in logs:
        if not is_error_level(line):
            continue
        fields = line.fields
        # The flag is the proxy's own classification; the message text is the fallback.
        mode = mode_for_flag(line.response_flags) or mode_for_text(f"{line.text} {fields.get('reason', '')}")
        if mode is None:
            continue
        flag = f" (response flag {line.response_flags})" if mode_for_flag(line.response_flags) else ""
        signals.append(
            Signal(
                mode=mode,
                kind=LOG,
                record_id=line.id,
                shows=f'{line.service} logged "{line.text}"{flag}',
                caller=line.service,
                upstream=_text(fields.get("upstream")) or envoy_upstream(line.upstream_cluster),
                subset=_text(fields.get("subset")),
                pod=_text(fields.get("pod")),
            )
        )
    return signals


def _from_spans(spans: Sequence[TraceSpan]) -> list[Signal]:
    by_id = {(span.trace_id, span.span_id): span for span in spans}
    signals = []
    for span in spans:
        if not span.failed:
            continue
        attributes = span.attributes
        parent = by_id.get((span.trace_id, span.parent_span_id))
        children = [other for other in spans if other.trace_id == span.trace_id and other.parent_span_id == span.span_id]
        status = attributes.get("http.response.status_code")
        flag = attributes.get("response_flags")
        subset = _text(attributes.get("subset") or attributes.get("rollout"))
        mode = mode_for_flag(flag) or mode_for_status(status)

        if mode:
            caller, upstream = span.service, None
            shows = f"{span.service} {span.span_kind} span answered {status}" + (f" with response flag {flag}" if mode_for_flag(flag) else "")
            if span.span_kind == "CLIENT":
                upstream = _text(attributes.get("server.address")) or envoy_upstream(_text(attributes.get("upstream_cluster")))
                if not children:
                    # Errata item 8: the missing SERVER span is itself evidence.
                    shows += f"; the trace has no {upstream} SERVER span, so the call never reached {upstream}"
        elif _answered_by_callee(span, parent):
            # No flag: the callee's own SERVER span failed, so the upstream itself answered with the error.
            mode, caller, upstream = UPSTREAM_ERROR, parent.service, span.service
            subset = subset or _text(parent.attributes.get("subset"))
            shows = f"{span.service} SERVER span answered {status}: the call from {parent.service} reached it and it failed"
        elif span.span_kind == "CLIENT" and any(_answered_by_callee(child, span) for child in children):
            mode, caller = UPSTREAM_ERROR, span.service
            upstream = _text(attributes.get("server.address"))
            shows = f"{span.service} CLIENT span got {status} from {upstream} with no proxy response flag"
        else:
            continue  # a span that only passes an error on tells nothing about the mode

        signals.append(
            Signal(
                mode=mode,
                kind=SPAN,
                record_id=span.id,
                shows=shows,
                caller=caller,
                upstream=upstream,
                subset=subset,
                pod=_text(attributes.get("k8s.pod.name")),
            )
        )
    return signals


def _answered_by_callee(span: TraceSpan, parent: TraceSpan | None) -> bool:
    return (
        span.failed
        and span.span_kind == "SERVER"
        and parent is not None
        and parent.span_kind == "CLIENT"
        and parent.service != span.service
    )


def _text(value: object) -> str | None:
    return str(value) if value not in (None, "") else None


def _most_common(values: Iterable[str | None]) -> str | None:
    tally = Tally(value for value in values if value)
    return tally.most_common(1)[0][0] if tally else None
