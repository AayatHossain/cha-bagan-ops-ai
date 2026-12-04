"""Reads the organizers' compact fixture files (statement Appendix A.2)."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from chabagan.core.model import (
    CanaryRoute,
    ConfigRevision,
    Dataset,
    DatasetContents,
    LogLine,
    MetricSeries,
    RemediationAttempt,
    RequestObservation,
    ServiceEntry,
    SyncController,
    TraceSpan,
)

PART1 = "part1"  # the statement as written
CORRECTED = "corrected"  # the Section 17 corrected readings
READINGS = (PART1, CORRECTED)


def dataset_id(reading: str, scenario: str) -> str:
    return f"{reading}/{scenario}"


def available_scenarios(fixtures_dir: Path, reading: str) -> list[str]:
    """Scenario ids listed for a reading; none if that reading was not generated."""
    index_path = _folder(fixtures_dir, reading) / "index.json"
    if not index_path.exists():
        return []
    index = json.loads(index_path.read_text(encoding="utf-8"))
    return [scenario["id"] for scenario in index["scenarios"]]


def read_scenario(fixtures_dir: Path, reading: str, scenario: str) -> DatasetContents:
    """Load one scenario: requests, metric series, logs, spans, change history and the service directory."""
    path = _folder(fixtures_dir, reading) / f"scenario-{scenario}.compact.json"
    data = json.loads(path.read_text(encoding="utf-8"))

    window_start = datetime.fromisoformat(data["window"]["start"]).astimezone(timezone.utc)
    window_end = datetime.fromisoformat(data["window"]["end"]).astimezone(timezone.utc)
    dataset = Dataset(
        id=dataset_id(reading, scenario),
        scenario=scenario,
        reading=reading,
        title=data["title"],
        window_start=window_start,
        window_end=window_end,
    )
    context = data.get("context", {})
    return DatasetContents(
        dataset=dataset,
        requests=_requests(data["request_observations"], window_start),
        metric_series=[_metric_series(record) for record in data.get("metric_series", [])],
        services=[
            ServiceEntry(id=entry["id"], owner=entry["owner"], edge_path=entry["edge_path"])
            for entry in context.get("services", [])
        ],
        log_lines=[_log_line(record) for record in data.get("log_lines", [])],
        trace_spans=[_trace_span(record) for record in data.get("trace_spans", [])],
        config_revisions=[_config_revision(record) for record in data.get("config_revisions", [])],
        remediation_attempts=_remediation_attempts(context),
        canary_routes=[
            CanaryRoute(route=entry["route"], subset=entry["subset"], weight_percent=entry["weight_percent"])
            for entry in context.get("active_canary_routes", [])
        ],
        controllers=[_controller(entry) for entry in context.get("controllers", [])],
    )


def _requests(observations: dict, window_start: datetime) -> list[RequestObservation]:
    """Expand the compact request rows into records.

    Column names are declared once; each row is an array in that order.
    A row's id is its one-based position, and its timestamp is a number of
    seconds after the window start.
    """
    columns = observations["columns"]
    requests = []
    for position, row in enumerate(observations["rows"], start=1):
        record = dict(zip(columns, row))
        requests.append(
            RequestObservation(
                id=f"REQ-{position:05d}",
                timestamp=window_start + timedelta(seconds=record["timestamp"]),
                route=record["route"],
                service=record["service"],
                outcome=record["outcome"],
                attempt_number=record["attempt_number"],
                is_canary=record["is_canary"],
                mesh_rejected=record["mesh_rejected"],
                latency_ms=record["latency_ms"],
            )
        )
    return requests


def _metric_series(record: dict) -> MetricSeries:
    return MetricSeries(
        id=record["id"],
        name=record["name"],
        labels={name: str(value) for name, value in record["labels"].items()},
        window_start=_utc(record["window_start"]),
        window_end=_utc(record["window_end"]),
        value=record["value"],
    )


def _log_line(record: dict) -> LogLine:
    return LogLine(
        id=record["id"],
        timestamp=_utc(record["timestamp"]),
        service=record["service"],
        level=record["level"],
        message=record["message"],
        trace_id=record.get("trace_id"),
        response_flags=record.get("response_flags"),
        upstream_cluster=record.get("upstream_cluster"),
        request_id=record.get("request_id"),
        reporter=record.get("reporter"),
    )


def _trace_span(record: dict) -> TraceSpan:
    return TraceSpan(
        id=record["id"],
        trace_id=record["trace_id"],
        span_id=record["span_id"],
        parent_span_id=record.get("parent_span_id"),
        service=record["service"],
        span_kind=record["span_kind"],
        status_code=record["status_code"],
        attributes=record.get("attributes", {}),
    )


def _config_revision(record: dict) -> ConfigRevision:
    return ConfigRevision(
        id=record["id"],
        repository=record["repository"],
        path=record["path"],
        object_kind=record["object_kind"],
        object_name=record["object_name"],
        field=record["field"],
        previous_value=str(record["previous_value"]),
        current_value=str(record["current_value"]),
        commit_sha=record["commit_sha"],
        author=record["author"],
        committed_at=_utc(record["committed_at"]),
        message=record["message"],
        is_emergency=bool(record.get("is_emergency", False)),
        merged_at=_utc(record.get("merged_at")),
        synced_at=_utc(record.get("synced_at")),
    )


def _controller(entry: dict) -> SyncController:
    return SyncController(
        name=entry["name"],
        app=entry.get("app", entry["name"]),
        path=entry["path"],
        self_heal=bool(entry.get("self_heal", False)),
        revert_within_seconds=entry.get("revert_within_seconds"),
    )


def _remediation_attempts(context: dict) -> list[RemediationAttempt]:
    """The fixture records at most one earlier remediation, under context.remediation_attempt."""
    attempt = context.get("remediation_attempt")
    if not attempt:
        return []
    return [
        RemediationAttempt(
            at=_utc(attempt["at"]),
            action=attempt["action"],
            target=attempt["target"],
            applied_value=str(attempt["applied_value"]),
            note=attempt.get("note", ""),
        )
    ]


def _utc(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text).astimezone(timezone.utc) if text else None


def _folder(fixtures_dir: Path, reading: str) -> Path:
    if reading not in READINGS:
        raise ValueError(f"unknown reading '{reading}', expected one of {', '.join(READINGS)}")
    return fixtures_dir / "corrected" if reading == CORRECTED else fixtures_dir
