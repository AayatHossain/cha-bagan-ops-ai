"""The error budget against the worked example in statement Appendix C."""
from datetime import timedelta

import pytest

from chabagan.core.error_budget import compute_error_budget

FIVE_MINUTES = timedelta(minutes=5)
THIRTY_DAYS = timedelta(days=30)


def test_appendix_c_worked_example():
    # 100 requests a second, 99.9% over 30 days: a budget of 259,200 failures.
    budget = compute_error_budget(30_000, 4_260, FIVE_MINUTES, THIRTY_DAYS, allowed_error_rate=0.001)

    assert budget.requests_per_second == pytest.approx(100)
    assert budget.budget_requests == pytest.approx(259_200)
    assert budget.consumed_fraction == pytest.approx(0.0164, abs=0.0001)


def test_a_healthy_system_spends_its_budget_at_the_appendix_c_pace():
    # Failing at exactly the allowed 0.1% for 5 minutes uses about 0.0116% of the budget.
    budget = compute_error_budget(30_000, 30, FIVE_MINUTES, THIRTY_DAYS, allowed_error_rate=0.001)
    assert budget.consumed_fraction == pytest.approx(0.000116, abs=0.000001)


def test_remaining_budget_never_goes_below_zero():
    budget = compute_error_budget(30_000, 30_000, FIVE_MINUTES, timedelta(days=1), allowed_error_rate=0.001)
    assert budget.consumed_fraction > 1
    assert budget.remaining_fraction == 0.0


def test_no_traffic_gives_an_empty_budget_not_a_crash():
    budget = compute_error_budget(0, 0, timedelta(0), THIRTY_DAYS, allowed_error_rate=0.001)
    assert (budget.budget_requests, budget.consumed_fraction, budget.remaining_fraction) == (0.0, 0.0, 1.0)
