"""What the telemetry itself says about the pipeline that carried it (R7), and how well the signals join (R9).

Pure functions over the records the platform already reads. Each check answers ok,
gap (something cannot be known or joined) or fault (the pipeline broke something),
and names the records it is about.
"""
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Sequence

from chabagan.core.model import CounterSeries, LogLine, TraceSpan

OK, GAP, FAULT = "ok", "gap", "fault"
REQUEST_ID_KEYS = ("x-request-id", "http.request.header.x-request-id", "request_id")


@dataclass(frozen=True)
class Check:
    name: str
    outcome: str  # OK, GAP or FAULT
    detail: str
    records: tuple[str, ...] = field(default_factory=tuple)

    def record(self) -> dict:
        return {**asdict(self), "records": list(self.records[:10]), "record_count": len(self.records)}


# ---- R7: faults in the pipeline ----

def pipeline_checks(spans: Sequence[TraceSpan], exemplar_storage: bool | None, duplicates_dropped: int,
                    sampling_replicas: Sequence[str] | None = None) -> list[Check]:
    return [_propagation(spans), _completeness(spans), _split_sampling(sampling_replicas), _exemplars(exemplar_storage),
            _duplicates(duplicates_dropped)]


def _propagation(spans: Sequence[TraceSpan]) -> Check:
    """A CLIENT span is always made inside some caller's work; with no parent, the trace context was lost on the way."""
    orphans = [span.span_id for span in spans if span.span_kind == "CLIENT" and not span.parent_span_id]
    if not orphans:
        return Check("trace propagation", OK, "Every CLIENT span has a parent: the trace context arrived intact.")
    return Check("trace propagation", FAULT, f"{len(orphans)} CLIENT span(s) arrived with no parent: the traceparent header was "
                 "lost between services. They are still used as evidence of calls that left the caller.", tuple(orphans))


def _completeness(spans: Sequence[TraceSpan]) -> Check:
    """A span whose parent is not in its own trace: the trace arrived in pieces (a split tail sampler, or a span lost)."""
    by_trace = defaultdict(set)
    for span in spans:
        by_trace[span.trace_id].add(span.span_id)
    broken = sorted({span.trace_id for span in spans if span.parent_span_id and span.parent_span_id not in by_trace[span.trace_id]})
    if not broken:
        return Check("trace completeness", OK, "Every span's parent is in the same trace: no trace arrived in pieces.")
    return Check("trace completeness", FAULT, f"{len(broken)} trace(s) arrived incomplete: a span's parent is missing. Tail sampling "
                 "on more than one Collector without trace-id routing splits a trace, so each half is judged alone.", tuple(broken))


def _split_sampling(replicas: Sequence[str] | None) -> Check:
    """Tail sampling judges a whole trace. With spans spread over several Collectors, each judges only its part:
    a part with no error span is sampled like a healthy trace and usually dropped, so error traces lose spans."""
    if replicas is None:
        return Check("tail sampling", GAP, "The Collectors' own metrics could not be read.")
    if len(replicas) <= 1:
        return Check("tail sampling", OK, f"{len(replicas) or 'No'} Collector judged traces in the last 15 minutes: every trace is judged whole.")
    return Check("tail sampling", FAULT, f"{len(replicas)} Collectors judged traces in the last 15 minutes with no trace-id routing in "
                 "front of them: each judges only part of a trace, so a part with no error span can be dropped and an error trace "
                 "can arrive with spans missing.", tuple(replicas))


def _exemplars(storage: bool | None) -> Check:
    if storage is None:
        return Check("exemplars", GAP, "Prometheus could not be asked whether it keeps exemplars.")
    if storage:
        return Check("exemplars", OK, "Prometheus keeps exemplars: a metric point can lead to the trace behind it.")
    return Check("exemplars", GAP, "Prometheus runs without exemplar storage, so exemplars are dropped: a metric point cannot be "
                 "joined to its trace. Metrics and traces are joined by service and time instead.")


def _duplicates(dropped: int) -> Check:
    if not dropped:
        return Check("double counting", OK, "No record was returned twice.")
    return Check("double counting", OK, f"{dropped} record(s) came back twice (sent again after an outage) and were counted once.")


# ---- R9: joins between the signals ----

def join_checks(counters: Sequence[CounterSeries], logs: Sequence[LogLine], spans: Sequence[TraceSpan]) -> list[Check]:
    return [_logs_to_traces(logs, spans), _request_ids(logs, spans), _service_names(counters, spans)]


def _logs_to_traces(logs: Sequence[LogLine], spans: Sequence[TraceSpan]) -> Check:
    traces = {span.trace_id for span in spans}
    named = [line for line in logs if line.trace_id]
    missing = [line.id for line in named if line.trace_id not in traces]
    if not named:
        return Check("log to trace (trace_id)", GAP, "No log line carries a trace_id: logs cannot be joined to traces.")
    if missing:
        return Check("log to trace (trace_id)", GAP, f"{len(named) - len(missing)} of {len(named)} log lines join to a stored trace; "
                     f"{len(missing)} name a trace that is not stored (sampled out, or lost on the way).", tuple(missing))
    return Check("log to trace (trace_id)", OK, f"All {len(named)} log lines with a trace_id join to a stored trace.")


def _request_ids(logs: Sequence[LogLine], spans: Sequence[TraceSpan]) -> Check:
    in_logs = {line.request_id for line in logs if line.request_id}
    in_spans = {str(span.attributes[key]) for span in spans for key in REQUEST_ID_KEYS if span.attributes.get(key)}
    if not in_logs or not in_spans:
        where = "logs" if not in_logs else "spans"
        return Check("x-request-id", GAP, f"No x-request-id in the {where}: this join is not possible on this data.")
    joined = in_logs & in_spans
    return Check("x-request-id", OK if joined else GAP, f"{len(joined)} request id(s) appear in both logs and spans.", tuple(sorted(joined)))


def _service_names(counters: Sequence[CounterSeries], spans: Sequence[TraceSpan]) -> Check:
    """Counters name services by label, spans by service.name; an Envoy cluster name is normalised to the service it points at."""
    in_counters = {normalise_service(value) for series in counters for key, value in series.labels.items()
                   if key in ("destination_service", "source_workload", "cluster", "workload") and value}
    in_spans = {span.service for span in spans} | {str(span.attributes.get("server.address")) for span in spans if span.attributes.get("server.address")}
    shared = sorted(in_counters & in_spans)
    unmatched = sorted(in_spans - in_counters)
    if not shared:
        return Check("service names", GAP, "No service is named the same way in the counters and the spans.")
    detail = f"{len(shared)} service(s) join across counters and spans after normalising labels ({', '.join(shared)})."
    if unmatched:
        detail += f" Only in spans: {', '.join(unmatched)}."
    return Check("service names", OK, detail, tuple(shared))


def normalise_service(value: str) -> str:
    """outbound|8080||ledger-service.payments.svc.cluster.local -> ledger-service; a plain name stays as it is."""
    host = value.split("|")[-1] if "|" in value else value
    return host.split(".")[0]
