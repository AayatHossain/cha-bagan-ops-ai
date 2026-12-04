"""Traffic the indicator leaves out, reported on its own (statement Section 17, corrections 4 and 9).

Canary and rate-limited requests do not count against the SLO, but they are
still real users failing, so the platform reports canary health and the shed
rate next to the indicator. Retries do not count either; what they cost the
upstream is reported as retry load.

These figures read the request fields directly, not the exclusion rules, so
they stay visible even when a rule is switched off.
"""
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.model import MetricSeries, RequestObservation

# Envoy's cluster counters behind the retry figures.
ATTEMPTS_COUNTER = "envoy_cluster_upstream_rq_total"
RETRIES_COUNTER = "envoy_cluster_upstream_rq_retry"


@dataclass(frozen=True)
class CanaryHealth:
    requests: int  # requests routed to the canary
    errors: int

    @property
    def error_rate(self) -> float:
        return _ratio(self.errors, self.requests)


@dataclass(frozen=True)
class Shedding:
    requests: int  # every request, shed or not
    shed: int  # rejected by the mesh's local rate limiter

    @property
    def shed_rate(self) -> float:
        return _ratio(self.shed, self.requests)


@dataclass(frozen=True)
class RetryLoad:
    attempts: int  # every attempt sent upstream (upstream_rq_total)
    retries: int  # attempts after the first (upstream_rq_retry)
    failed_attempts: int
    failed_requests: int  # original requests whose first attempt failed

    @property
    def failed_attempt_rate(self) -> float:
        return _ratio(self.failed_attempts, self.attempts)

    @property
    def attempts_per_failed_request(self) -> float | None:
        """Only a failed request is retried, so every retry belongs to one of them."""
        if not self.failed_requests:
            return None
        return (self.failed_requests + self.retries) / self.failed_requests

    @property
    def load_amplification(self) -> float:
        """How much more the upstream received than the users sent: total / (total - retries)."""
        original_requests = self.attempts - self.retries
        return self.attempts / original_requests if original_requests else 1.0


@dataclass(frozen=True)
class CounterCheck:
    """A mesh counter set beside the same figure counted from the request rows."""

    name: str
    series_ids: tuple[str, ...]  # the metric series the value was read from
    value: float
    counted_from_requests: int

    @property
    def agrees(self) -> bool:
        return self.value == self.counted_from_requests


@dataclass(frozen=True)
class ExcludedTraffic:
    canary: CanaryHealth
    shedding: Shedding
    retries: RetryLoad


def summarise_excluded_traffic(requests: Sequence[RequestObservation]) -> ExcludedTraffic:
    canary = [request for request in requests if request.is_canary]
    first_attempts = [request for request in requests if request.attempt_number == 1]

    return ExcludedTraffic(
        canary=CanaryHealth(requests=len(canary), errors=_count_errors(canary)),
        shedding=Shedding(requests=len(requests), shed=sum(1 for request in requests if request.mesh_rejected)),
        retries=RetryLoad(
            attempts=len(requests),
            retries=len(requests) - len(first_attempts),
            failed_attempts=_count_errors(requests),
            failed_requests=_count_errors(first_attempts),
        ),
    )


def check_retry_counters(
    retries: RetryLoad, metric_series: Sequence[MetricSeries], service: str
) -> tuple[CounterCheck, ...]:
    """Read the mesh's retry counters and compare them with the request rows.

    The request rows stay the source of every figure. The counters are shown
    as evidence; a dataset without them gives an empty result.
    """
    counted = {ATTEMPTS_COUNTER: retries.attempts, RETRIES_COUNTER: retries.retries}
    checks = []
    for name, counted_from_requests in counted.items():
        # Cluster counters are reported by the calling workload's sidecar.
        matching = [s for s in metric_series if s.name == name and s.labels.get("workload") == service]
        if matching:
            checks.append(
                CounterCheck(
                    name=name,
                    series_ids=tuple(series.id for series in matching),
                    value=sum(series.value for series in matching),
                    counted_from_requests=counted_from_requests,
                )
            )
    return tuple(checks)


def _count_errors(requests: Sequence[RequestObservation]) -> int:
    return sum(1 for request in requests if request.failed)


def _ratio(part: int, whole: int) -> float:
    return part / whole if whole else 0.0
