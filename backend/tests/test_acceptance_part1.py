"""Checks the Observe stage against the organizers' expected numbers for scenarios A-H.

acceptance/cases-part1.json is copied unchanged from the organizers' repository
(tests/acceptance/cases-part1.json).
"""
import json
from pathlib import Path

import pytest

CASES = json.loads((Path(__file__).parent / "acceptance" / "cases-part1.json").read_text(encoding="utf-8"))["cases"]
CASES_BY_ID = {case["id"]: case for case in CASES}
CORRECTED_CASES = [case for case in CASES if "corrected" in case]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_part1_reading(case, config, observe_payments):
    observation = observe_payments(config, case["id"])
    indicator = observation.indicator

    assert indicator.total_requests == case["requests"]
    assert indicator.raw_errors == case["raw_errors"]
    _assert_excluded(indicator, case.get("excluded", {}))

    if "user_visible" in case:
        expected = case["user_visible"]
        assert indicator.user_visible_errors == expected["errors"]
        assert indicator.user_visible_total == expected["total"]
        assert indicator.error_rate == pytest.approx(expected["error_rate"], abs=0.0005)
        assert observation.burn_rate == pytest.approx(expected["burn_rate"], rel=0.01)


@pytest.mark.parametrize("case", CORRECTED_CASES, ids=lambda case: case["id"])
def test_corrected_reading(case, config, observe_payments):
    """Every value Section 17 corrects must be checked; an unknown key fails instead of being skipped."""
    observation = observe_payments(config, case["id"], reading="corrected")
    expected = dict(case["corrected"])

    if "excluded" in expected:
        _assert_excluded(observation.indicator, expected.pop("excluded"))
    if "user_visible" in expected:
        _assert_user_visible(observation, expected.pop("user_visible"))
    for name in ("failed_attempt_rate", "attempts_per_failed_request", "load_amplification"):
        if name in expected:
            assert getattr(observation.excluded_traffic.retries, name) == pytest.approx(expected.pop(name), rel=0.01)

    assert not expected, f"corrected values not checked: {sorted(expected)}"


def test_retry_counters_behind_the_amplification_are_reported(config, observe_payments):
    # Scenario D: "upstream_rq_retry and upstream_rq_total shown".
    # The counters are read from the stored metric series, and agree with the request rows.
    expected = CASES_BY_ID["D"]["metrics"]
    counters = {check.name: check for check in observe_payments(config, "D", reading="corrected").retry_counters}

    assert counters["envoy_cluster_upstream_rq_total"].value == expected["upstream_rq_total"]
    assert counters["envoy_cluster_upstream_rq_retry"].value == expected["upstream_rq_retry"]
    assert all(check.agrees and check.series_ids for check in counters.values())


def test_a_dataset_without_retry_counters_reports_none(config, observe_payments):
    assert observe_payments(config, "A", reading="corrected").retry_counters == ()


def test_shed_rate_is_reported(config, observe_payments):
    # Scenario C: "corrected: also report the shed rate".
    case = CASES_BY_ID["C"]
    shedding = observe_payments(config, "C", reading="corrected").excluded_traffic.shedding
    assert shedding.shed == case["excluded"]["mesh-local-rate-limit"]
    assert shedding.shed_rate == pytest.approx(case["excluded"]["mesh-local-rate-limit"] / case["requests"])


def test_canary_health_is_reported(config, observe_payments):
    # Scenario B, Section 17 correction 9: excluded canary requests are still real users failing.
    case = CASES_BY_ID["B"]
    canary = observe_payments(config, "B", reading="corrected").excluded_traffic.canary
    assert canary.requests == case["corrected"]["excluded"]["canary-route"]
    # "4,242 failing canary requests": every canary request fails.
    assert canary.errors == canary.requests
    assert canary.error_rate == 1.0


def _assert_user_visible(observation, expected: dict):
    assert observation.indicator.user_visible_errors == expected["errors"]
    assert observation.indicator.user_visible_total == expected["total"]
    assert observation.burn_rate == pytest.approx(expected["burn_rate"], rel=0.01)


def _assert_excluded(indicator, expected_by_rule: dict):
    removed = {effect.rule_id: effect.matched for effect in indicator.exclusions}
    for rule_id, count in expected_by_rule.items():
        assert removed[rule_id] == count
