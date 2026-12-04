"""Turns the Attribute stage's result, and the stored evidence records, into JSON.

Every evidence entry carries the full record it points at, so the page can
open the exact metric series, log line or trace span a claim rests on.
"""
from chabagan.adapters.api_json import dataset_to_json, timestamp
from chabagan.core.attribution.attribute import AttributionReport, ServiceAttribution
from chabagan.core.attribution.changes import Change
from chabagan.core.attribution.finding import Cause, Evidence, Finding, RuledOut
from chabagan.core.attribution.reasoning import Proposal
from chabagan.core.attribution.signals import LOG, METRIC
from chabagan.core.model import ConfigRevision, LogLine, MetricSeries, TraceSpan


def attribution_to_json(report: AttributionReport) -> dict:
    records = _RecordLookup(report)
    return {
        "dataset": dataset_to_json(report.dataset),
        "evaluated_at": timestamp(report.evaluated_at),
        "display_utc_offset": report.display_utc_offset,
        "services": [_service(service, records) for service in report.services],
    }


def observations_to_json(
    metric_series: list[MetricSeries], log_lines: list[LogLine], trace_spans: list[TraceSpan]
) -> dict:
    return {
        "metric_series": [metric_to_json(series) for series in metric_series],
        "log_lines": [log_to_json(line) for line in log_lines],
        "trace_spans": [span_to_json(span) for span in trace_spans],
    }


def metric_to_json(series: MetricSeries) -> dict:
    return {
        "id": series.id,
        "name": series.name,
        "labels": dict(series.labels),
        "window_start": timestamp(series.window_start),
        "window_end": timestamp(series.window_end),
        "value": series.value,
    }


def log_to_json(line: LogLine) -> dict:
    return {
        "id": line.id,
        "timestamp": timestamp(line.timestamp),
        "service": line.service,
        "level": line.level,
        "message": line.message,
        "trace_id": line.trace_id,
        "response_flags": line.response_flags,
        "upstream_cluster": line.upstream_cluster,
        "request_id": line.request_id,
        "reporter": line.reporter,
    }


def span_to_json(span: TraceSpan) -> dict:
    return {
        "id": span.id,
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "service": span.service,
        "span_kind": span.span_kind,
        "status_code": span.status_code,
        "attributes": dict(span.attributes),
    }


def revision_to_json(revision: ConfigRevision) -> dict:
    return {
        "id": revision.id,
        "repository": revision.repository,
        "path": revision.path,
        "object_kind": revision.object_kind,
        "object_name": revision.object_name,
        "field": revision.field,
        "previous_value": revision.previous_value,
        "current_value": revision.current_value,
        "commit_sha": revision.commit_sha,
        "author": revision.author,
        "committed_at": timestamp(revision.committed_at),
        "merged_at": timestamp(revision.merged_at),
        "synced_at": timestamp(revision.synced_at),
        "message": revision.message,
        "is_emergency": revision.is_emergency,
    }


class _RecordLookup:
    """Finds the stored record behind an evidence entry."""

    def __init__(self, report: AttributionReport):
        self._metrics = {series.id: series for series in report.metric_series}
        self._logs = {line.id: line for line in report.log_lines}
        self._spans = report.trace_spans

    def record(self, evidence: Evidence) -> dict:
        if evidence.kind == METRIC:
            return metric_to_json(self._metrics[evidence.record_id])
        if evidence.kind == LOG:
            return log_to_json(self._logs[evidence.record_id])
        span = next(span for span in self._spans if span.id == evidence.record_id)
        # A span is read inside its trace: which calls surround it, and which are missing.
        trace = [span_to_json(other) for other in self._spans if other.trace_id == span.trace_id]
        return {**span_to_json(span), "trace": trace}


def _service(service: ServiceAttribution, records: _RecordLookup) -> dict:
    return {
        "service": service.service,
        "burning": service.burning,
        "reasoning": _reasoning(service),
        "findings": [_finding(finding, records) for finding in service.findings],
    }


def _reasoning(service: ServiceAttribution) -> dict:
    """Who read the evidence, with the exact input and output, so the step can be inspected."""
    trace = service.reasoning
    return {
        "reasoner": trace.reasoner,
        "model": trace.model,
        # When the configured reasoner failed, the rule reader answered instead and the failure is shown.
        "available": service.reasoning_failure is None,
        "failure": service.reasoning_failure,
        "request": trace.request,
        "response": trace.response,
        "input_tokens": trace.input_tokens,
        "output_tokens": trace.output_tokens,
        "seconds": trace.seconds,
        "cached": trace.cached,
    }


def _finding(finding: Finding, records: _RecordLookup) -> dict:
    mode, route = finding.mode, finding.canary_route
    return {
        "verdict": finding.verdict,
        "summary": finding.summary,
        "mode": {"id": mode.id, "title": mode.title, "explanation": mode.explanation} if mode else None,
        "call_path": {
            "caller": finding.caller,
            "upstream": finding.upstream,
            "subset": finding.subset,
            "pod": finding.pod,
            "canary_route": (
                {"route": route.route, "subset": route.subset, "weight_percent": route.weight_percent} if route else None
            ),
        },
        "affected": {
            "population": finding.affected.population,
            "failed": finding.affected.failed,
            "total": finding.affected.total,
        },
        "cause": _cause(finding.cause) if finding.cause else None,
        "candidates": [_cause(cause) for cause in finding.candidates],
        "evidence": [_evidence(item, records) for item in finding.evidence],
        "ruled_out": [_ruled_out(item, records) for item in finding.ruled_out],
        "unknowns": list(finding.unknowns),
        "review_reason": finding.review_reason,
        "missing": list(finding.missing),
        "proposal": _proposal(finding.proposal) if finding.proposal else None,
        "checks": [{"name": check.name, "passed": check.passed, "detail": check.detail} for check in finding.checks],
    }


def _proposal(proposal: Proposal) -> dict:
    """The reasoner's own account, shown beside the checked result."""
    cause, intent = proposal.cause, proposal.intent
    return {
        "failure_mode": proposal.failure_mode,
        "verdict": proposal.verdict,
        "narrative": proposal.narrative,
        "cause": (
            {
                "object": f"{cause.object_kind}/{cause.object_name}",
                "change_event": cause.change_event,
                "fields": [
                    {"field": field.field, "previous_value": field.previous_value, "current_value": field.current_value}
                    for field in cause.fields
                ],
            }
            if cause
            else None
        ),
        "intent": {"reading": intent.reading, "reason": intent.reason} if intent else None,
        "ruled_out": [
            {"alternative": item.alternative, "reason": item.reason, "evidence_ids": list(item.evidence_ids)}
            for item in proposal.ruled_out
        ],
        "unknowns": list(proposal.unknowns),
        "missing": list(proposal.missing),
    }


def _cause(cause: Cause) -> dict:
    onset = cause.onset
    return {
        "label": cause.label,
        "change": _change(cause.change),
        "fields": [
            {
                "field": field.field,
                "previous_value": field.previous_value,
                "current_value": field.current_value,
                "revision_id": field.revision_id,
            }
            for field in cause.fields
        ],
        "target_confirmed": cause.target_confirmed,
        "onset": {
            "effective_at": timestamp(onset.effective_at),
            "in_data": onset.in_data,
            "failed_before": onset.failed_before,
            "requests_before": onset.requests_before,
            "failed_after": onset.failed_after,
            "requests_after": onset.requests_after,
        },
    }


def _change(change: Change) -> dict:
    return {
        "kind": change.kind,
        "id": change.id,
        "object_kind": change.object_kind,
        "object_name": change.object_name,
        "object_ref": change.object_ref,
        "repository": change.repository,
        "path": change.path,
        "author": change.author,
        "message": change.message,
        "is_emergency": change.is_emergency,
        "committed_at": timestamp(change.committed_at),
        "merged_at": timestamp(change.merged_at),
        "synced_at": timestamp(change.synced_at),
        "effective_at": timestamp(change.effective_at),
    }


def _evidence(evidence: Evidence, records: _RecordLookup) -> dict:
    return {
        "kind": evidence.kind,
        "record_id": evidence.record_id,
        "shows": evidence.shows,
        "distinguishing": evidence.distinguishing,
        "matches_failed_count": evidence.matches_failed_count,
        "cited_as": evidence.cited_as,
        "record": records.record(evidence),
    }


def _ruled_out(ruled_out: RuledOut, records: _RecordLookup) -> dict:
    return {
        "alternative": ruled_out.alternative,
        "reason": ruled_out.reason,
        "evidence": [_evidence(item, records) for item in ruled_out.evidence],
    }


def counter_to_json(series) -> dict:
    """A summary of one 72-hour series: its points stay in the store; the page shows the shape, gaps and last value."""
    present = [value for value in series.values if value is not None]
    return {
        "id": series.id,
        "name": series.name,
        "labels": dict(series.labels),
        "kind": series.kind,
        "start": timestamp(series.start),
        "step_seconds": series.step_seconds,
        "points": len(series.values),
        "gaps": len(series.values) - len(present),
        "last": present[-1] if present else None,
    }


def change_to_json(change) -> dict:
    return {
        "id": change.id,
        "source": change.source,
        "at": timestamp(change.at),
        "actor": change.actor,
        "target": change.target,
        "field": change.field,
        "previous": change.previous,
        "current": change.current,
        "message": change.message,
        "details": dict(change.details),
    }
