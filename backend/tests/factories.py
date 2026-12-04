"""Small builders for made-up requests, so unit tests do not need the fixtures."""
from datetime import datetime, timedelta, timezone

from chabagan.core.model import RequestObservation

START = datetime(2026, 12, 3, tzinfo=timezone.utc)


def request(
    n: int = 0,
    *,
    failed: bool = False,
    canary: bool = False,
    rejected: bool = False,
    attempt: int = 1,
    at: datetime = START,
) -> RequestObservation:
    return RequestObservation(
        id=f"REQ-{n:05d}",
        timestamp=at,
        route="/v1/payments/charge",
        service="payments-api",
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
