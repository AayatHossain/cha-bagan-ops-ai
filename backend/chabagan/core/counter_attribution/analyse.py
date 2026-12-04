"""The attribution for Part II data: one verdict, the ranked suspects, the evidence and what is missing.

Verdicts: attributed (a change, with the counter that proves its mechanism),
dependency (the upstream's own dependency failed; mesh configuration cleared),
needs review (a suspect, but the confirming evidence is unavailable or ambiguous),
insufficient evidence (what is missing is listed), or no failure in the data.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Sequence

from chabagan.core.agent.guardrails import scan_input
from chabagan.core.counter_attribution import reading as r
from chabagan.core.counter_attribution.catalog import (
    EJECTIONS,
    MODE_TITLES,
    NO_HEALTHY,
    PARTIAL_EJECTION,
    SLOW,
    UPSTREAM_ERROR,
    mode_of,
)
from chabagan.core.counter_attribution.suspects import SUSPECT, UNAVAILABLE, Suspect, rank
from chabagan.core.model import ChangeRecord, CounterSeries, LogLine, TraceSpan

ATTRIBUTED, DEPENDENCY, NEEDS_REVIEW, INSUFFICIENT, NO_FAILURE = (
    "attributed", "dependency", "needs_review", "insufficient_evidence", "no_failure",
)
SLOW_SPAN_MS = 500  # an upstream SERVER span slower than this is slow


@dataclass(frozen=True)
class Telemetry:
    """Everything one dataset holds, as the analysis reads it."""

    counters: Sequence[CounterSeries]
    logs: Sequence[LogLine]
    spans: Sequence[TraceSpan]
    changes: Sequence[ChangeRecord]
    context: dict


@dataclass(frozen=True)
class CounterAnalysis:
    verdict: str
    mode: str | None
    title: str
    summary: str
    onset: datetime | None
    caller: str | None
    upstream: str | None
    failures: list[r.FailureClass]
    readings: dict[str, r.CounterReading]
    suspects: list[Suspect]
    cause: Suspect | None
    cause_fields: list[dict]  # every field the cause's change set: field, previous, current
    dependency: str | None
    discriminator: str | None
    evidence: list[dict]  # kind, record_id, shows
    missing: list[str]
    sources_searched: dict[str, int]  # source -> changes read from it
    injections: list[dict]  # text in the evidence that tries to instruct the agent: flagged, never followed
    affected_callers: list[str] = field(default_factory=list)
    slow_routes: list[str] = field(default_factory=list)
    alert_storm: dict | None = None  # many alerts from one cause: one incident


def analyse(data: Telemetry, onset: datetime | None, end: datetime, emergency_pattern: str, injection_patterns: Sequence[str]) -> CounterAnalysis:
    start, step = data.counters[0].start, data.counters[0].step_seconds
    window_start = onset or end - timedelta(minutes=30)
    first, last = r.window_indexes(start, step, window_start, end)
    failures = r.failure_classes(data.counters, first, last)
    readings = r.counter_readings(data.counters, first, last, data.context.get("proxy_stats_matcher", {}).get("inclusionRegexps", []))
    sources = {source: sum(1 for change in data.changes if change.source == source) for source in ("git", "gitops", "k8s_audit", "feature_flag")}
    injections = scan_input([(change.id, change.message) for change in data.changes] + [(line.id, line.message) for line in data.logs],
                            injection_patterns)
    mode, caller, upstream = _mode(failures, readings, data.spans, onset)
    if mode is None:
        return _no_failure(data, window_start, emergency_pattern, readings, sources, injections)

    failed = sum(failure.count for failure in failures if failure.reporter != "destination")
    suspects = rank(data.changes, mode, upstream, caller, window_start, readings, emergency_pattern, failed)
    evidence = _evidence(failures, suspects, readings, data, upstream, window_start)
    missing = _missing(evidence, data)
    verdict, cause, dependency, discriminator = _verdict(mode, suspects, data.logs, upstream, window_start, missing, failures)
    return CounterAnalysis(
        verdict=verdict, mode=mode, title=MODE_TITLES[mode],
        summary=_summary(verdict, mode, cause, dependency, caller, upstream, missing),
        onset=onset, caller=caller, upstream=upstream, failures=failures, readings=readings, suspects=suspects,
        cause=cause, cause_fields=_fields_of(cause, suspects), dependency=dependency, discriminator=discriminator,
        evidence=evidence, missing=missing,
        sources_searched=sources, injections=injections,
        affected_callers=sorted({failure.caller for failure in failures if failure.caller}),
        slow_routes=_slow_routes(data.spans, upstream) if mode == SLOW else [],
        alert_storm=_alert_storm(data.logs),
    )


def _mode(failures, readings, spans, onset) -> tuple[str | None, str | None, str | None]:
    """The kind of failure, from the largest failing class; without 5xx, from ejections or slow spans."""
    if failures:
        lead = failures[0]
        callers = [failure.caller for failure in failures if failure.caller]
        return mode_of(lead.flag, lead.code), lead.caller or (callers[0] if callers else None), lead.upstream
    ejections = readings.get(EJECTIONS)
    upstream = _slow_upstream(spans)
    if ejections and ejections.level:
        return PARTIAL_EJECTION, _first_caller(spans), upstream or _cluster_upstream(spans)
    if upstream and onset:
        return SLOW, _first_caller(spans), upstream
    return None, None, None


def _verdict(mode, suspects, logs, upstream, onset, missing, failures):
    found = _one_per_change([item for item in suspects if item.verdict == SUSPECT])
    unavailable = [item for item in suspects if item.verdict == UNAVAILABLE]
    if mode in (UPSTREAM_ERROR, SLOW) and not found:
        dependency = _dependency(logs, upstream, onset)
        if dependency:
            return DEPENDENCY, None, dependency, "The upstream answered the errors itself and no change on its path fits; its own log names the dependency."
        return (INSUFFICIENT if missing else NEEDS_REVIEW), None, None, None
    if not found:
        if unavailable:
            return NEEDS_REVIEW, unavailable[0], None, None
        return INSUFFICIENT, None, None, None
    cause = found[0]
    discriminator = _discriminator(mode, cause, suspects, failures)
    if missing:
        return NEEDS_REVIEW, cause, None, discriminator
    if len(found) > 1 and found[1].distance == cause.distance and found[1].counters == cause.counters:
        return NEEDS_REVIEW, cause, None, discriminator  # two changes fit equally: a person decides
    return ATTRIBUTED, cause, None, discriminator


def _fields_of(cause: Suspect | None, suspects: list[Suspect]) -> list[dict]:
    """All fields one change set: a commit that lowered two limits is one cause with two fields."""
    if cause is None:
        return []
    same = [item.change for item in suspects if item.change.id == cause.change.id and item.change.field]
    return [{"field": change.field, "previous": change.previous, "current": change.current} for change in same] or [
        {"field": cause.change.field, "previous": cause.change.previous, "current": cause.change.current}]


def _one_per_change(found: list[Suspect]) -> list[Suspect]:
    """One commit can set several fields: it is one suspect, kept at its best-ranked place."""
    seen, merged = set(), []
    for item in found:
        if item.change.id not in seen:
            seen.add(item.change.id)
            merged.append(item)
    return merged


def _discriminator(mode, cause: Suspect, suspects, failures) -> str:
    reporters = sorted({failure.reporter for failure in failures})
    runners_up = [item for item in _one_per_change([item for item in suspects if item.verdict == SUSPECT]) if item.change.id != cause.change.id]
    others = [item for item in suspects if item.verdict != SUSPECT and _relevant(item)]
    told_apart = "; ".join(
        [f"{item.change.id} also fits but comes second: {_second_because(item, cause)}" for item in runners_up[:2]]
        + [f"{item.change.id} ruled out: {item.reasons[0]}" for item in others[:3]]
    )
    where = f"{MODE_TITLES[mode].lower()} reported at {', '.join(reporters)}" if reporters else MODE_TITLES[mode].lower()
    return f"{where}; {cause.reasons[0]}" + (f". {told_apart}" if told_apart else "")


def _second_because(item: Suspect, cause: Suspect) -> str:
    if item.distance < timedelta(0) <= cause.distance:
        return f"made {int(-item.distance.total_seconds() // 60)} minute(s) after the failures began"
    if item.counters != cause.counters:
        return f"its counter ({item.reasons[0].split(' and ')[-1]}) is a precursor; the cause's counter counts the failed requests"
    later = int((item.change.at - cause.change.at).total_seconds() // 60)
    return f"made {later} minute(s) after {cause.change.id}, as the failures began: it cannot have started them"


def _relevant(item: Suspect) -> bool:
    """A ruled-out change worth naming beside the cause: on the path, not a read."""
    return not item.reasons[0].startswith(("a read", f"{item.change.target} is not on the failing path"))


def _evidence(failures, suspects, readings, data: Telemetry, upstream, onset) -> list[dict]:
    items = [{"kind": "metric", "record_id": failure.series_id,
              "shows": f"{failure.count:,.0f} x {failure.code} {failure.flag} reported at {failure.reporter}"} for failure in failures[:3]]
    for item in suspects:
        if item.verdict == SUSPECT:
            items += [{"kind": "metric", "record_id": series_id, "shows": "the mechanism counter that rose"} for series_id in item.counters[:2]]
            break
    ejections = readings.get(EJECTIONS)
    if ejections and ejections.level:
        items += [{"kind": "metric", "record_id": ejections.series_ids[0], "shows": f"{ejections.level:g} hosts ejected"}]
    if not failures:  # a slow upstream: the latency histogram is the metric that shows it
        items += [{"kind": "metric", "record_id": series.id, "shows": f"{series.name} {dict(series.labels).get('le', '')}".strip()}
                  for series in data.counters if series.name.startswith("istio_request_duration")][:2]
    items += [{"kind": "log", "record_id": line.id, "shows": line.text[:120]} for line in r.failing_logs(data.logs, onset)[:2]]
    if upstream:
        orphans = r.orphan_client_spans(data.spans, upstream)
        items += [{"kind": "span", "record_id": span.id, "shows": f"CLIENT call to {upstream} failed and never arrived (no SERVER span)"} for span in orphans[:2]]
        if not orphans:
            items += [{"kind": "span", "record_id": span.id, "shows": f"{upstream} SERVER span: {span.status_code}, {span.attributes.get('duration_ms', 0):g} ms"}
                      for span in _upstream_spans(data.spans, upstream)[:2]]
    return list({item["record_id"]: item for item in items}.values())


def _missing(evidence, data: Telemetry) -> list[str]:
    kinds = {item["kind"] for item in evidence}
    missing = []
    if "metric" not in kinds:
        missing.append("a metric series showing the failures")
    if "log" not in kinds:
        missing.append("log lines from the failing calls (none stored)" if not data.logs else "a log line from the failing calls")
    if "span" not in kinds:
        missing.append("trace spans (none stored: sampled out or not collected)" if not data.spans else "a trace span of a failing call")
    rewritten = [change for change in data.changes if change.source == "git" and (change.actor or "").startswith("unknown") and not change.field]
    missing += [f"the author, field and values of change {change.id} ({change.message})" for change in rewritten]
    return missing


def _dependency(logs, upstream, onset) -> str | None:
    """The upstream's own error log, naming what it depends on (for example its database pool)."""
    own = [line for line in logs if line.service == upstream and line.level.upper() in ("ERROR", "FATAL") and line.timestamp >= onset - timedelta(minutes=5)]
    return f"{upstream}: {own[0].text}" if own else None


def _no_failure(data, onset, emergency_pattern, readings, sources, injections) -> CounterAnalysis:
    """Nothing failed. The changes on the traced call path are still judged, so each says why it did not bite."""
    suspects = rank(data.changes, "overflow", _cluster_upstream(data.spans), _first_caller(data.spans), onset, readings, emergency_pattern)
    return CounterAnalysis(
        verdict=NO_FAILURE, mode=None, title="No failure in the data",
        summary="No failed request and no slow upstream were recorded in this window: there is nothing to attribute.",
        onset=None, caller=None, upstream=None, failures=[], readings=readings, suspects=suspects, cause=None, cause_fields=[],
        dependency=None, discriminator=None, evidence=[], missing=[], sources_searched=sources, injections=injections,
    )


def _summary(verdict, mode, cause, dependency, caller, upstream, missing) -> str:
    where = f"{caller} calling {upstream}" if caller else upstream or "the service"
    if verdict == ATTRIBUTED:
        change = cause.change
        return f"{MODE_TITLES[mode]}: {where}. Cause: {change.target} {change.field} {change.previous} -> {change.current} ({change.source} {change.id})."
    if verdict == DEPENDENCY:
        return f"{MODE_TITLES[mode]}: {where}. No mesh change explains it; the upstream's dependency failed ({dependency})."
    if verdict == NEEDS_REVIEW and cause:
        return f"{MODE_TITLES[mode]}: {where}. Suspect {cause.change.id} ({cause.reasons[0]}); a person has to decide."
    if verdict == INSUFFICIENT:
        return f"{MODE_TITLES[mode]}: {where}. Insufficient evidence to name a cause. Missing: {'; '.join(missing)}."
    return f"{MODE_TITLES[mode]}: {where}. No change fits; a person has to look."


def _slow_routes(spans, upstream) -> list[str]:
    slow_traces = {span.trace_id for span in r.slow_spans(spans, upstream, SLOW_SPAN_MS)}
    return sorted({str(span.attributes.get("http.route")) for span in spans  # the user-facing routes, not the upstream's own
                   if span.trace_id in slow_traces and span.span_kind == "SERVER" and span.service != upstream and span.attributes.get("http.route")})


def _slow_upstream(spans) -> str | None:
    slow = [span for span in spans if span.span_kind == "SERVER" and float(span.attributes.get("duration_ms", 0)) >= SLOW_SPAN_MS and span.parent_span_id]
    return slow[0].service if slow else None


def _cluster_upstream(spans) -> str | None:
    clients = [span for span in spans if span.span_kind == "CLIENT" and span.attributes.get("upstream_cluster")]
    return str(clients[0].attributes.get("server.address")) if clients else None


def _first_caller(spans) -> str | None:
    roots = [span for span in spans if span.span_kind == "SERVER" and not span.parent_span_id]
    return roots[0].service if roots else None


def _upstream_spans(spans, upstream):
    return [span for span in spans if span.service == upstream and span.span_kind == "SERVER"]


def _alert_storm(logs) -> dict | None:
    alerts = [line for line in logs if line.text.lower().startswith("alert firing")]
    if len(alerts) < 3:
        return None
    services = sorted({line.text.split(":", 1)[1].split(" error")[0].strip() if ":" in line.text else line.service for line in alerts})
    return {"alerts": len(alerts), "services": services, "first": min(line.timestamp for line in alerts).isoformat()}
