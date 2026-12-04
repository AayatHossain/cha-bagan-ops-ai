"""Multi-window burn rate (R1, statement Section 5 and Appendix C).

burn rate = observed error rate / error rate the objective allows

A ladder tier fires only when its long window and its short window both burn
at or above the tier's factor. The long window shows the burn is significant;
the short window shows it is still happening.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from chabagan.core.model import RequestObservation
from chabagan.core.slo_config import CLEAN_PRIOR, BurnTier


@dataclass(frozen=True)
class WindowBurn:
    window: timedelta
    requests: int  # user-visible requests found inside the window
    errors: int
    coverage: float  # share of the window the stored data covers, 0 to 1
    burn_rate: float


@dataclass(frozen=True)
class TierResult:
    tier: BurnTier
    long: WindowBurn
    short: WindowBurn

    @property
    def fires(self) -> bool:
        return self.long.burn_rate >= self.tier.factor and self.short.burn_rate >= self.tier.factor

    @property
    def short_window_alone_fires(self) -> bool:
        """What a single-window alert would decide. Shown for comparison only."""
        return self.short.burn_rate >= self.tier.factor


def evaluate_ladder(
    requests: Sequence[RequestObservation],
    ladder: Sequence[BurnTier],
    allowed_error_rate: float,
    evaluated_at: datetime,
    data_start: datetime,
    missing_history: str,
) -> tuple[TierResult, ...]:
    """Evaluate every tier on user-visible requests (exclusions already applied)."""

    def burn(window: timedelta) -> WindowBurn:
        return window_burn(requests, window, allowed_error_rate, evaluated_at, data_start, missing_history)

    return tuple(TierResult(tier, burn(tier.long_window), burn(tier.short_window)) for tier in ladder)


def window_burn(
    requests: Sequence[RequestObservation],
    window: timedelta,
    allowed_error_rate: float,
    evaluated_at: datetime,
    data_start: datetime,
    missing_history: str,
) -> WindowBurn:
    """Burn rate over the window that ends at evaluated_at."""
    window_start = evaluated_at - window
    inside = [request for request in requests if window_start <= request.timestamp < evaluated_at]
    errors = sum(1 for request in inside if request.failed)
    error_rate = errors / len(inside) if inside else 0.0

    # The stored data may begin after the window does (a 5-minute fixture
    # against a 1-hour window). Coverage says how much of the window is real.
    covered = evaluated_at - max(window_start, data_start)
    coverage = max(0.0, min(1.0, covered / window))

    if missing_history == CLEAN_PRIOR:
        # The unobserved part is assumed to carry the same traffic with no
        # errors, which dilutes the observed rate.
        error_rate *= coverage

    return WindowBurn(
        window=window,
        requests=len(inside),
        errors=errors,
        coverage=coverage,
        burn_rate=error_rate / allowed_error_rate,
    )
