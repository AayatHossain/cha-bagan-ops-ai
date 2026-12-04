"""The two-window rule, on an hour of made-up traffic (the fixtures only hold 5 minutes)."""
from datetime import datetime, timedelta, timezone

import pytest

from chabagan.core.burn_rate import evaluate_ladder
from chabagan.core.model import RequestObservation
from chabagan.core.slo_config import RATE_HELD, BurnTier

START = datetime(2026, 12, 3, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
TIER1 = BurnTier(tier=1, long_window=timedelta(hours=1), short_window=timedelta(minutes=5), factor=14.4, action="page")
ALLOWED_ERROR_RATE = 0.001


def _hour_of_traffic(failing_share_in_last_5_minutes: float) -> list[RequestObservation]:
    """100 requests a minute for an hour; failures happen only in the last 5 minutes."""
    requests = []
    for minute in range(60):
        failures = int(100 * failing_share_in_last_5_minutes) if minute >= 55 else 0
        for n in range(100):
            requests.append(
                RequestObservation(
                    id=f"REQ-{minute:02d}-{n:03d}",
                    timestamp=START + timedelta(minutes=minute),
                    route="/v1/payments/charge",
                    service="payments-api",
                    outcome="error" if n < failures else "success",
                    attempt_number=1,
                    is_canary=False,
                    mesh_rejected=False,
                    latency_ms=50,
                )
            )
    return requests


def _tier1(requests):
    return evaluate_ladder(requests, [TIER1], ALLOWED_ERROR_RATE, END, START, RATE_HELD)[0]


def test_short_blip_does_not_fire():
    # 3% failures for 5 minutes: 30x on the short window, only 2.5x across the hour.
    result = _tier1(_hour_of_traffic(0.03))

    assert result.short.burn_rate > TIER1.factor
    assert result.long.burn_rate < TIER1.factor
    assert result.short_window_alone_fires
    assert not result.fires


def test_heavy_burn_fires_on_both_windows():
    # 50% failures for 5 minutes: 500x on the short window, about 42x across the hour.
    result = _tier1(_hour_of_traffic(0.5))

    assert result.long.coverage == 1.0
    assert result.fires


# --- Window edges and the missing-history assumption ---------------------------------

from chabagan.core.burn_rate import window_burn  # noqa: E402
from chabagan.core.slo_config import CLEAN_PRIOR  # noqa: E402

from factories import request  # noqa: E402


def _burn(requests, window, missing_history=RATE_HELD, data_start=START):
    return window_burn(requests, window, ALLOWED_ERROR_RATE, END, data_start, missing_history)


def test_window_includes_its_start_and_excludes_its_end():
    window = timedelta(minutes=5)
    at_start = request(1, failed=True, at=END - window)
    at_end = request(2, failed=True, at=END)
    just_before_start = request(3, failed=True, at=END - window - timedelta(microseconds=1))

    assert _burn([at_start, at_end, just_before_start], window).requests == 1


def test_burn_exactly_at_the_factor_fires():
    # 6 failures in 1,000 requests is 0.6%: exactly 6x against a 0.1% allowance.
    tier = BurnTier(tier=2, long_window=timedelta(hours=1), short_window=timedelta(minutes=5), factor=6, action="page")
    requests = [request(n, failed=n < 6, at=END - timedelta(minutes=1)) for n in range(1000)]

    result = evaluate_ladder(requests, [tier], ALLOWED_ERROR_RATE, END, END - timedelta(minutes=5), RATE_HELD)[0]
    assert result.short.burn_rate == pytest.approx(6)
    assert result.fires


def test_rate_held_and_clean_prior_differ_only_by_coverage():
    # Five minutes of data at 14.2% against a one-hour window (statement Section 17, item 5).
    data_start = END - timedelta(minutes=5)
    requests = [request(n, failed=n < 142, at=data_start + timedelta(seconds=n % 300)) for n in range(1000)]

    held = _burn(requests, timedelta(hours=1), RATE_HELD, data_start)
    clean = _burn(requests, timedelta(hours=1), CLEAN_PRIOR, data_start)

    assert held.coverage == clean.coverage == pytest.approx(5 / 60)
    assert held.burn_rate == pytest.approx(142)
    assert clean.burn_rate == pytest.approx(142 * 5 / 60)  # 11.8x, below the 14.4x page threshold


def test_an_empty_window_burns_nothing():
    assert _burn([], timedelta(hours=1)).burn_rate == 0.0
