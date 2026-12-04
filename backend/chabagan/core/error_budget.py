"""The error budget (R1, statement Appendix C).

An objective of 99.9% over 30 days allows 0.1% of that window's requests to
fail. That allowance is the budget; every user-visible failure spends it.
"""
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class ErrorBudget:
    allowed_error_rate: float
    requests_per_second: float  # observed traffic, assumed steady across the budget window
    budget_requests: float  # failures the objective allows over the whole window
    consumed_requests: int  # user-visible failures seen so far

    @property
    def consumed_fraction(self) -> float:
        return self.consumed_requests / self.budget_requests if self.budget_requests else 0.0

    @property
    def remaining_fraction(self) -> float:
        return max(0.0, 1 - self.consumed_fraction)


def compute_error_budget(
    user_visible_total: int,
    user_visible_errors: int,
    observed: timedelta,
    budget_window: timedelta,
    allowed_error_rate: float,
) -> ErrorBudget:
    """Size the budget from the traffic seen during the observed period."""
    observed_seconds = observed.total_seconds()
    requests_per_second = user_visible_total / observed_seconds if observed_seconds > 0 else 0.0
    expected_requests = requests_per_second * budget_window.total_seconds()
    return ErrorBudget(
        allowed_error_rate=allowed_error_rate,
        requests_per_second=requests_per_second,
        budget_requests=expected_requests * allowed_error_rate,
        consumed_requests=user_visible_errors,
    )
