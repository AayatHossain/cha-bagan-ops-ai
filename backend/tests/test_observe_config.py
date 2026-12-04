"""A configuration change must recompute the result from the same stored data (R1)."""
from dataclasses import replace

import pytest

from chabagan.core.slo_config import CLEAN_PRIOR


def _fired(observation) -> list[int]:
    return [result.tier.tier for result in observation.fired_tiers]


def test_changing_the_objective_moves_burn_rate_budget_and_tiers(config, observe_payments):
    strict = observe_payments(config, "A")
    assert strict.burn_rate == pytest.approx(142, rel=0.01)
    assert _fired(strict) == [1, 2, 3, 4]
    assert strict.budget.consumed_fraction == pytest.approx(0.0164, abs=0.0001)  # Appendix C: 1.64%

    relaxed_slo = replace(config.services[0], objective=0.99)
    relaxed = observe_payments(replace(config, services=(relaxed_slo,)), "A")

    # 14.2% against a 1% allowance is 14.2x: just under tier 1's 14.4x.
    assert relaxed.burn_rate == pytest.approx(14.2, rel=0.01)
    assert _fired(relaxed) == [2, 3, 4]
    assert relaxed.budget.consumed_fraction == pytest.approx(0.00164, abs=0.00001)
    assert relaxed.indicator.error_rate == strict.indicator.error_rate


def test_each_exclusion_reports_the_rate_without_it(config, observe_payments):
    indicator = observe_payments(config, "B").indicator
    canary = next(effect for effect in indicator.exclusions if effect.rule_id == "canary-route")

    # Every canary request failed, and without the rule the dashboard's 14.2% comes back.
    assert canary.matched == canary.matched_errors == 4080
    assert canary.error_rate_without == pytest.approx(indicator.raw_error_rate)
    assert indicator.error_rate == pytest.approx(0.007, abs=0.0005)


def test_disabling_an_exclusion_puts_its_requests_back(config, observe_payments):
    rules = tuple(replace(rule, enabled=rule.id != "canary-route") for rule in config.exclusions)
    indicator = observe_payments(replace(config, exclusions=rules), "B").indicator

    assert indicator.user_visible_total == indicator.total_requests
    assert indicator.error_rate == pytest.approx(indicator.raw_error_rate)
    disabled = next(effect for effect in indicator.exclusions if effect.rule_id == "canary-route")
    assert disabled.matched == 4080 and disabled.error_rate_without is None


def test_clean_prior_dilutes_the_long_window(config, observe_payments):
    """Statement Section 17, item 5: with a clean prior 55 minutes the 1-hour burn is 11.8x."""
    observation = observe_payments(replace(config, missing_history=CLEAN_PRIOR), "A")
    tier1 = observation.tiers[0]

    assert tier1.long.coverage == pytest.approx(5 / 60)
    assert tier1.long.burn_rate == pytest.approx(11.8, abs=0.05)
    assert tier1.short.burn_rate == pytest.approx(142, rel=0.01)
    assert tier1.short_window_alone_fires and not tier1.fires
