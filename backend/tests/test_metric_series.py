"""Which service a metric series belongs to: exact names only."""
from chabagan.core.excluded_traffic import ATTEMPTS_COUNTER, RETRIES_COUNTER, check_retry_counters, summarise_excluded_traffic
from chabagan.core.model import MetricSeries

from factories import START, request


def series(name: str, value: float = 1, n: int = 1, **labels: str) -> MetricSeries:
    return MetricSeries(id=f"MET-{n}", name=name, labels=labels, window_start=START, window_end=START, value=value)


def test_a_label_value_names_the_service():
    assert series("up", job="payments-api").names_service("payments-api")
    assert series("http_requests_total", service="payments-api", source="gateway-edge").names_service("gateway-edge")


def test_an_envoy_cluster_label_names_the_upstream_service():
    cluster = "outbound|8080||ledger-service.payments.svc.cluster.local"
    assert series("envoy_cluster_upstream_cx_overflow", cluster=cluster, workload="payments-api").names_service("ledger-service")


def test_a_similar_name_is_not_a_match():
    assert not series("up", job="fx-rates-cache").names_service("fx-rates-service")
    assert not series("ready", deployment="ledger-service-canary").names_service("ledger-service")
    assert not series("ready", pod="payments-api-7d9f8c6b5-x4k2p").names_service("payments-api")


def test_retry_counters_are_compared_with_the_request_rows():
    requests = [request(1, failed=True), request(2, failed=True, attempt=2), request(3)]
    retries = summarise_excluded_traffic(requests).retries
    metric_series = [
        series(ATTEMPTS_COUNTER, value=3, n=1, workload="payments-api"),
        series(RETRIES_COUNTER, value=5, n=2, workload="payments-api"),
        series(RETRIES_COUNTER, value=9, n=3, workload="another-service"),
    ]

    attempts, retried = check_retry_counters(retries, metric_series, "payments-api")

    assert (attempts.series_ids, attempts.value, attempts.agrees) == (("MET-1",), 3, True)
    # The counter says 5 retries but the request rows hold 1: shown as a disagreement, not hidden.
    assert (retried.value, retried.counted_from_requests, retried.agrees) == (5, 1, False)
