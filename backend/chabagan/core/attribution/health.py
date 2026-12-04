"""What the evidence says about whether a service is up.

Used to tell "the upstream failed" from "the upstream is fine and a limit
turned the call away" (R2).
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.attribution.signals import LOG, METRIC, SPAN
from chabagan.core.model import LogLine, MetricSeries, TraceSpan


@dataclass(frozen=True)
class HealthFact:
    kind: str  # METRIC, LOG or SPAN
    record_id: str
    healthy: bool
    shows: str


def health_of(
    service: str, metrics: Sequence[MetricSeries], logs: Sequence[LogLine], spans: Sequence[TraceSpan]
) -> list[HealthFact]:
    """Every record that speaks about the service's own health. Names are matched exactly."""
    return [*_from_metrics(service, metrics), *_from_logs(service, logs), *_from_spans(service, spans)]


def _from_metrics(service: str, metrics: Sequence[MetricSeries]) -> list[HealthFact]:
    wanted = {
        series.labels.get("deployment"): series.value for series in metrics if series.name.endswith("spec_replicas")
    }
    facts = []
    for series in metrics:
        if series.name.endswith("replicas_ready") and series.labels.get("deployment") == service:
            of_wanted = f" of {wanted[service]:,g}" if service in wanted else ""
            facts.append(
                HealthFact(METRIC, series.id, series.value > 0, f"{service} has {series.value:,g}{of_wanted} replicas ready")
            )
        elif series.name == "up" and series.labels.get("job") == service:
            state = "up" if series.value > 0 else "down"
            facts.append(HealthFact(METRIC, series.id, series.value > 0, f"the scrape target {service} is {state}"))
    return facts


def _from_logs(service: str, logs: Sequence[LogLine]) -> list[HealthFact]:
    facts = []
    for line in logs:
        if line.service != service:
            continue
        status = line.fields.get("status")
        if line.level.lower() in ("fatal", "critical"):
            facts.append(HealthFact(LOG, line.id, False, f'{service} logged a fatal error: "{line.text}"'))
        elif isinstance(status, int) and 200 <= status < 300:
            facts.append(HealthFact(LOG, line.id, True, f'{service} logged "{line.text}" with status {status}'))
    return facts


def _from_spans(service: str, spans: Sequence[TraceSpan]) -> list[HealthFact]:
    return [
        HealthFact(
            SPAN,
            span.id,
            not span.failed,
            f"{service} answered {span.attributes.get('http.response.status_code')} in trace {span.trace_id}",
        )
        for span in spans
        if span.service == service and span.span_kind == "SERVER"
    ]
