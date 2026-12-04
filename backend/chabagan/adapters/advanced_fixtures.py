"""Reads the Part II fixtures: scenarios I to Q and the variants (fixtures/advanced/).

They hold 72 hours of one-minute counters, OTLP traces and logs, and change
events from four sources; there are no request rows. Everything is
translated here, at the edge, into the platform's own records (the
Anti-Corruption Layer): OTLP attribute names, the old and new status-code
attribute, the `Service_Name` label, and the git events' `previous`/`current`.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from chabagan.core.model import (
    ChangeRecord,
    ConfigRevision,
    CounterSeries,
    Dataset,
    DatasetContents,
    LogLine,
    ServiceEntry,
    SyncController,
    TraceSpan,
)

ADVANCED = "advanced"  # scenarios I to Q
VARIANT = "variant"  # the ten variants
SPAN_KINDS = {1: "INTERNAL", 2: "SERVER", 3: "CLIENT", 4: "PRODUCER", 5: "CONSUMER"}
STATUS_CODE = "http.response.status_code"
OLD_STATUS_CODE = "http.status_code"  # the legacy name Envoy still sends
SERVICE_NAME_KEYS = ("service.name", "Service_Name")
# The folder of a manifest names its kind: destinationrules/ledger-service.yaml is DestinationRule/ledger-service.
KINDS = {"destinationrules": "DestinationRule", "virtualservices": "VirtualService", "envoyfilters": "EnvoyFilter",
         "deployments": "Deployment", "configmaps": "ConfigMap", "services": "Service"}


def available_advanced(fixtures_dir: Path) -> list[tuple[str, str]]:
    """(reading, name) for every scenario and variant listed in fixtures/advanced/index.json."""
    index_path = fixtures_dir / "advanced" / "index.json"
    if not index_path.exists():
        return []
    index = json.loads(index_path.read_text(encoding="utf-8"))
    scenarios = [(ADVANCED, item["id"]) for item in index.get("scenarios", [])]
    variants = [(VARIANT, Path(item["file"]).stem if isinstance(item, dict) else Path(item).stem) for item in index.get("variants", [])]
    return scenarios + variants


def read_advanced(fixtures_dir: Path, reading: str, name: str) -> DatasetContents:
    path = fixtures_dir / "advanced" / (f"scenario-{name}.json" if reading == ADVANCED else f"variants/{name}.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    window = data["window"]
    start = _utc(window["start"])
    dataset = Dataset(id=f"{reading}/{name}", scenario=name, reading=reading, title=data["title"],
                      window_start=start, window_end=_utc(window["end"]))
    spans = _spans(data["otlp"].get("traces") or {})
    logs = _logs(data["otlp"].get("logs") or {}, name)
    counters = [_counter(item, index, start, window["step_seconds"]) for index, item in enumerate(data["counters"], start=1)]
    changes = [_change(item, index) for index, item in enumerate(data["change_events"], start=1)]
    context = data.get("context") or {}
    return DatasetContents(
        dataset=dataset,
        requests=[],
        services=_services(counters, spans, logs),
        log_lines=logs,
        trace_spans=spans,
        config_revisions=_revisions(data["change_events"]),
        controllers=[_controller(item) for item in context.get("controllers") or []],
        counter_series=counters,
        change_records=changes,
        context=context,
    )


# ---- counters ----

def _counter(item: dict, index: int, start: datetime, step_seconds: int) -> CounterSeries:
    values = tuple(None if value is None else float(value) for value in item["values"])
    return CounterSeries(id=f"CTR-{index}", name=item["name"], labels={key: str(value) for key, value in item["labels"].items()},
                         kind=item.get("type", "counter"), start=start, step_seconds=step_seconds, values=values)


# ---- OTLP traces and logs ----

def _spans(traces: dict) -> list[TraceSpan]:
    spans = []
    for resource in traces.get("resourceSpans", []):
        service = _service_name(resource.get("resource", {}).get("attributes", []))
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                attributes = _attributes(span.get("attributes", []))
                attributes["duration_ms"] = (int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1_000_000
                spans.append(TraceSpan(
                    id=span["spanId"],
                    trace_id=span["traceId"],
                    span_id=span["spanId"],
                    parent_span_id=span.get("parentSpanId") or None,  # empty: broken propagation, or a root
                    service=_service_name(span.get("attributes", [])) or service,
                    span_kind=SPAN_KINDS.get(span.get("kind"), "INTERNAL"),
                    status_code="ERROR" if (span.get("status") or {}).get("code") == 2 else "OK",
                    attributes=attributes,
                ))
    return spans


def _logs(logs: dict, name: str) -> list[LogLine]:
    lines = []
    for resource in logs.get("resourceLogs", []):
        service = _service_name(resource.get("resource", {}).get("attributes", []))
        for scope in resource.get("scopeLogs", []):
            for record in scope.get("logRecords", []):
                attributes = _attributes(record.get("attributes", []))
                lines.append(LogLine(
                    id=f"LOG-{name}-{len(lines) + 1}",
                    timestamp=_from_nanos(record["timeUnixNano"]),
                    service=_service_name(record.get("attributes", [])) or service,
                    level=record.get("severityText", "INFO"),
                    message=_value(record.get("body") or {}) or "",
                    trace_id=record.get("traceId") or None,
                    response_flags=attributes.get("response_flags"),
                    upstream_cluster=attributes.get("upstream_cluster"),
                ))
    return lines


def _attributes(pairs: list[dict]) -> dict:
    """OTLP key/value pairs as a plain dict. The legacy status-code name is read as the stable one."""
    attributes = {pair["key"]: _value(pair["value"]) for pair in pairs}
    if OLD_STATUS_CODE in attributes:
        attributes.setdefault(STATUS_CODE, attributes.pop(OLD_STATUS_CODE))
    for key in SERVICE_NAME_KEYS:
        attributes.pop(key, None)
    return attributes


def _service_name(pairs: list[dict]) -> str | None:
    """service.name, or the mislabelled Service_Name some records carry: both name the same thing."""
    found = {pair["key"]: _value(pair["value"]) for pair in pairs}
    return next((str(found[key]) for key in SERVICE_NAME_KEYS if found.get(key)), None)


def _value(value: dict):
    if "stringValue" in value:
        return value["stringValue"]
    if "intValue" in value:
        return int(value["intValue"])
    if "doubleValue" in value:
        return float(value["doubleValue"])
    if "boolValue" in value:
        return bool(value["boolValue"])
    return None


# ---- change events ----

def _change(item: dict, index: int) -> ChangeRecord:
    """One change from any of the four sources, in one shape."""
    source = item["source"]
    details = {key: value for key, value in item.items() if key not in ("source", "at")}
    if source == "git":
        kind, name = _object(item.get("path", ""))
        return ChangeRecord(item["sha"], source, _utc(item["at"]), item.get("author"), f"{kind}/{name}", item.get("field"),
                            _text(item.get("previous")), _text(item.get("current")), item.get("message", ""), details)
    if source == "k8s_audit":
        kind, _, name = item.get("resource", "").partition("/")
        return ChangeRecord(f"AUDIT-{index}", source, _utc(item["at"]), item.get("user"), _audit_target(kind, name),
                            item.get("field"), _text(item.get("previous")), _text(item.get("value")),
                            item.get("note") or f"{item.get('verb')} {item.get('resource')}", details)
    if source == "feature_flag":
        return ChangeRecord(f"FLAG-{index}", source, _utc(item["at"]), item.get("actor"), f"flag/{item['flag']}", "state",
                            _text(item.get("previous")), _text(item.get("current")), f"flag {item['flag']}", details)
    target = f"app/{item.get('app') or item.get('name')}"
    message = f"{item.get('controller')} {item.get('event')}: {item.get('result') or ''} {item.get('reason') or ''}".strip()
    return ChangeRecord(f"GITOPS-{index}", source, _utc(item["at"]), item.get("initiated_by") or item.get("controller"),
                        target, None, None, item.get("revision") or item.get("image"), message, details)


def _revisions(events: list[dict]) -> list[ConfigRevision]:
    """Git events as configuration revisions, so the attribution reads them like Part I's; synced by a later gitops event."""
    synced = {event.get("revision"): _utc(event["at"]) for event in events if event["source"] == "gitops" and event.get("event") == "sync"}
    revisions = []
    for event in events:
        if event["source"] != "git" or not event.get("field"):
            continue
        kind, name = _object(event.get("path", ""))
        revisions.append(ConfigRevision(
            id=f"{event['sha']}-{len(revisions) + 1}",
            repository=event.get("repo", ""),
            path=event.get("path", ""),
            object_kind=kind,
            object_name=name,
            field=event["field"],
            previous_value=_text(event.get("previous")) or "",
            current_value=_text(event.get("current")) or "",
            commit_sha=event["sha"],
            author=event.get("author") or "unknown",
            committed_at=_utc(event["at"]),
            message=event.get("message", ""),
            is_emergency=bool(event.get("is_emergency", False)),
            synced_at=synced.get(event["sha"]),
        ))
    return revisions


def _object(path: str) -> tuple[str, str]:
    folder, _, file = path.partition("/")
    if not file:
        return "Unknown", path or "unknown"
    return KINDS.get(folder, folder.rstrip("s").capitalize()), Path(file).stem


def _audit_target(kind: str, name: str) -> str:
    singular = {"destinationrule": "DestinationRule", "virtualservice": "VirtualService", "configmap": "ConfigMap"}
    return f"{singular.get(kind, kind.capitalize())}/{name}"


def _controller(entry: dict) -> SyncController:
    return SyncController(
        name=entry["name"],
        app=entry.get("app") or entry.get("name"),
        path=entry["path"],
        self_heal=bool(entry.get("self_heal", entry.get("prune", False) and entry["name"] == "flux")),
        revert_within_seconds=entry.get("revert_within_seconds"),
        kind=entry.get("kind", entry["name"]),
        interval_seconds=_seconds(entry.get("interval")),
    )


# ---- small helpers ----

def _services(counters: list[CounterSeries], spans: list[TraceSpan], logs: list[LogLine]) -> list[ServiceEntry]:
    """The services the telemetry names. These files carry no service directory, so owners are unknown."""
    names = {span.service for span in spans} | {line.service for line in logs}
    for series in counters:
        names |= {series.labels.get(key) for key in ("destination_service", "source_workload")} - {None}
    return [ServiceEntry(id=name, owner="unknown", edge_path=False) for name in sorted(names)]


def _seconds(text: str | None) -> int | None:
    if not text:
        return None
    units = {"s": 1, "m": 60, "h": 3600}
    return int(text[:-1]) * units[text[-1]] if text[-1] in units and text[:-1].isdigit() else None


def _text(value) -> str | None:
    return None if value is None else str(value)


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def _from_nanos(nanos: str) -> datetime:
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(nanos) // 1000)
