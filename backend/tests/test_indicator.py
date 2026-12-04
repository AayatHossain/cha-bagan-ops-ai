"""The user-visible indicator and its exclusions, on small made-up request sets."""
import pytest

from chabagan.core.exclusions import Condition, ExclusionRule
from chabagan.core.indicator import compute_indicator

from factories import request

CANARY = ExclusionRule("canary-route", True, (Condition("is_canary", "eq", True),))
RATE_LIMITED = ExclusionRule("mesh-local-rate-limit", True, (Condition("mesh_rejected", "eq", True),))
RETRY = ExclusionRule("retried-attempt", True, (Condition("attempt_number", "gt", 1),))
RULES = (CANARY, RATE_LIMITED, RETRY)


def _effect(indicator, rule_id):
    return next(effect for effect in indicator.exclusions if effect.rule_id == rule_id)


def test_no_requests_gives_zero_rates_not_a_crash():
    indicator = compute_indicator([], RULES)
    assert (indicator.error_rate, indicator.raw_error_rate, indicator.success_ratio) == (0.0, 0.0, 1.0)


def test_everything_excluded_gives_zero_rate_not_a_crash():
    indicator = compute_indicator([request(1, failed=True, canary=True)], RULES)
    assert indicator.user_visible_total == 0
    assert indicator.error_rate == 0.0
    assert indicator.raw_error_rate == 1.0


def test_a_failed_retry_is_not_a_second_user_failure():
    # One user request failed, then its retry failed too: one user-visible failure.
    indicator = compute_indicator([request(1, failed=True), request(2, failed=True, attempt=2)], RULES)
    assert indicator.raw_errors == 2
    assert (indicator.user_visible_errors, indicator.user_visible_total) == (1, 1)


def test_a_request_matching_two_rules_is_removed_once_and_counted_by_both():
    requests = [request(1, failed=True, canary=True, attempt=2), request(2), request(3)]
    indicator = compute_indicator(requests, RULES)

    assert indicator.user_visible_total == 2
    assert _effect(indicator, "canary-route").matched == 1
    assert _effect(indicator, "retried-attempt").matched == 1
    # Switching off only the canary rule still leaves the retry rule removing it.
    assert _effect(indicator, "canary-route").error_rate_without == 0.0


def test_rate_without_a_rule_puts_back_only_that_rules_requests():
    requests = [request(1, failed=True, canary=True), request(2, failed=True, rejected=True), request(3), request(4)]
    indicator = compute_indicator(requests, RULES)

    assert indicator.error_rate == 0.0
    assert _effect(indicator, "canary-route").error_rate_without == pytest.approx(1 / 3)
    assert _effect(indicator, "mesh-local-rate-limit").error_rate_without == pytest.approx(1 / 3)
    assert _effect(indicator, "retried-attempt").error_rate_without == 0.0


def test_a_disabled_rule_still_reports_what_it_would_remove():
    disabled_canary = ExclusionRule("canary-route", False, CANARY.conditions)
    indicator = compute_indicator([request(1, failed=True, canary=True), request(2)], (disabled_canary,))

    effect = _effect(indicator, "canary-route")
    assert (effect.matched, effect.matched_errors, effect.error_rate_without) == (1, 1, None)
    assert indicator.error_rate == 0.5


def test_any_outcome_other_than_success_is_a_failure():
    timeout = request(1)
    timeout = type(timeout)(**{**timeout.__dict__, "outcome": "timeout"})
    assert compute_indicator([timeout, request(2)], RULES).user_visible_errors == 1


def test_a_rule_needs_every_condition_to_match():
    canary_retry = ExclusionRule("canary-retry", True, CANARY.conditions + RETRY.conditions)
    requests = [request(1, canary=True), request(2, attempt=2), request(3, canary=True, attempt=2)]
    assert _effect(compute_indicator(requests, (canary_retry,)), "canary-retry").matched == 1
