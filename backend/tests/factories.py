"""Small builders for made-up requests, so unit tests do not need the fixtures."""
from datetime import datetime, timedelta, timezone

from chabagan.core.model import (
    ConfigRevision,
    Dataset,
    DatasetContents,
    LogLine,
    MetricSeries,
    RequestObservation,
    ServiceEntry,
    TraceSpan,
)

START = datetime(2026, 12, 3, tzinfo=timezone.utc)


def request(
    n: int = 0,
    *,
    failed: bool = False,
    canary: bool = False,
    rejected: bool = False,
    attempt: int = 1,
    at: datetime = START,
    service: str = "payments-api",
) -> RequestObservation:
    return RequestObservation(
        id=f"REQ-{n:05d}",
        timestamp=at,
        route="/v1/payments/charge",
        service=service,
        outcome="error" if failed else "success",
        attempt_number=attempt,
        is_canary=canary,
        mesh_rejected=rejected,
        latency_ms=50,
    )


def steady_traffic(minutes: int, per_minute: int, failing_per_minute: int, end: datetime) -> list[RequestObservation]:
    """Evenly spread traffic over the minutes before `end`."""
    requests = []
    for minute in range(minutes):
        at = end - timedelta(minutes=minutes - minute)
        for n in range(per_minute):
            requests.append(request(minute * per_minute + n, failed=n < failing_per_minute, at=at))
    return requests


# ---- Builders for evidence records. Ids are arbitrary on purpose: nothing may depend on them. ----

END = START + timedelta(minutes=5)


def metric(record_id: str, name: str, value: float, **labels: str) -> MetricSeries:
    return MetricSeries(id=record_id, name=name, labels=labels, window_start=START, window_end=END, value=value)


def log(
    record_id: str,
    service: str,
    message: str,
    *,
    level: str = "warn",
    flags: str | None = None,
    trace_id: str | None = None,
    at: datetime = START + timedelta(minutes=4),
) -> LogLine:
    return LogLine(
        id=record_id, timestamp=at, service=service, level=level, message=message, trace_id=trace_id, response_flags=flags
    )


def span(
    record_id: str,
    service: str,
    kind: str,
    attributes: dict | None = None,
    *,
    trace: str = "trace-1",
    parent: str | None = None,
    failed: bool = True,
) -> TraceSpan:
    return TraceSpan(
        id=record_id,
        trace_id=trace,
        span_id=record_id,
        parent_span_id=parent,
        service=service,
        span_kind=kind,
        status_code="ERROR" if failed else "OK",
        attributes=attributes or {},
    )


def revision(
    record_id: str,
    object_name: str,
    field: str,
    previous: str,
    current: str,
    *,
    kind: str = "DestinationRule",
    sha: str = "abc1234",
    minutes_before_end: float = 10,
    author: str = "someone@example.test",
    message: str = "change a setting",
    emergency: bool = False,
) -> ConfigRevision:
    return ConfigRevision(
        id=record_id,
        repository="infra/mesh",
        path=f"objects/{object_name}.yaml",
        object_kind=kind,
        object_name=object_name,
        field=field,
        previous_value=previous,
        current_value=current,
        commit_sha=sha,
        author=author,
        committed_at=END - timedelta(minutes=minutes_before_end),
        message=message,
        is_emergency=emergency,
    )


def dataset_contents(requests, services: list[str], **records) -> DatasetContents:
    """A five-minute dataset. Every listed service is on the edge path."""
    return DatasetContents(
        dataset=Dataset(id="test/X", scenario="X", reading="test", title="made up", window_start=START, window_end=END),
        requests=requests,
        services=[ServiceEntry(id=name, owner="TEAM", edge_path=True) for name in services],
        **records,
    )


def failing_traffic(service: str, total: int = 1000, failed: int = 100) -> list[RequestObservation]:
    """Requests spread over the five minutes, the first `failed` of every batch failing."""
    return [
        request(n, failed=n % (total // failed) == 0, at=START + timedelta(seconds=n * 300 // total), service=service)
        for n in range(total)
    ]
