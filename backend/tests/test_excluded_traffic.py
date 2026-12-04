"""Canary health, shed rate and retry load, on small made-up request sets."""
import pytest

from chabagan.core.excluded_traffic import summarise_excluded_traffic

from factories import request


def test_no_requests_gives_zero_rates_not_a_crash():
    traffic = summarise_excluded_traffic([])
    assert (traffic.canary.error_rate, traffic.shedding.shed_rate) == (0.0, 0.0)
    assert traffic.retries.failed_attempt_rate == 0.0
    assert traffic.retries.attempts_per_failed_request is None
    assert traffic.retries.load_amplification == 1.0


def test_canary_health_counts_only_canary_requests():
    requests = [request(1, canary=True, failed=True), request(2, canary=True), request(3, failed=True)]
    canary = summarise_excluded_traffic(requests).canary
    assert (canary.requests, canary.errors, canary.error_rate) == (2, 1, 0.5)


def test_shed_rate_is_the_share_of_all_requests_the_mesh_rejected():
    requests = [request(1, rejected=True, failed=True), request(2), request(3), request(4)]
    shedding = summarise_excluded_traffic(requests).shedding
    assert (shedding.shed, shedding.shed_rate) == (1, 0.25)


def test_retry_load_separates_user_requests_from_attempts():
    # Ten user requests. One fails and is retried twice, failing both times.
    requests = [request(n) for n in range(9)]
    requests += [request(9, failed=True), request(10, failed=True, attempt=2), request(11, failed=True, attempt=3)]
    retries = summarise_excluded_traffic(requests).retries

    assert (retries.attempts, retries.retries) == (12, 2)
    assert (retries.failed_attempts, retries.failed_requests) == (3, 1)
    assert retries.failed_attempt_rate == pytest.approx(3 / 12)
    assert retries.attempts_per_failed_request == 3
    assert retries.load_amplification == pytest.approx(12 / 10)


def test_no_retries_means_no_amplification():
    retries = summarise_excluded_traffic([request(1, failed=True), request(2)]).retries
    assert retries.attempts_per_failed_request == 1
    assert retries.load_amplification == 1.0
