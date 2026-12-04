"""Internal against user-visible error rate, with the retry amplification from the mesh's counters (R3).

Each retry is caused by a failed attempt, and each request that still fails
ends on one more failed attempt. So with the counters:
    failed attempts             = retries + user-visible failures
    failed attempt rate         = failed attempts / all attempts
    attempts per failed request = failed attempts / user-visible failures
    load amplification          = all attempts / (all attempts - retries)
The budget is charged on the user-visible rate only, never on the attempts.
"""
from dataclasses import asdict, dataclass
from typing import Sequence

from chabagan.core.excluded_traffic import ATTEMPTS_COUNTER, RETRIES_COUNTER, CounterCheck


@dataclass(frozen=True)
class Amplification:
    measured: bool  # False when the mesh reported no attempt and retry counters
    attempts: float
    retries: float
    counter_series: list[str]  # the series the figures came from
    user_visible_failures: int
    user_visible_requests: int
    user_visible_error_rate: float
    failed_attempts: float
    failed_attempt_rate: float
    attempts_per_failed_request: float
    load_amplification: float
    note: str

    def record(self) -> dict:
        return asdict(self)


def retry_amplification(counters: Sequence[CounterCheck], indicator: dict) -> Amplification:
    by_name = {check.name: check for check in counters}
    attempts_check, retries_check = by_name.get(ATTEMPTS_COUNTER), by_name.get(RETRIES_COUNTER)
    failures, requests, rate = indicator["user_visible_errors"], indicator["user_visible_total"], indicator["error_rate"]
    if attempts_check is None or retries_check is None:
        return Amplification(
            False, 0, 0, [], failures, requests, rate, 0, 0.0, 0.0, 1.0,
            f"No {ATTEMPTS_COUNTER} and {RETRIES_COUNTER} counters for this service, so no amplification is claimed.",
        )
    attempts, retries = attempts_check.value, retries_check.value
    failed_attempts = retries + failures
    amplification = Amplification(
        measured=True,
        attempts=attempts,
        retries=retries,
        counter_series=[*attempts_check.series_ids, *retries_check.series_ids],
        user_visible_failures=failures,
        user_visible_requests=requests,
        user_visible_error_rate=rate,
        failed_attempts=failed_attempts,
        failed_attempt_rate=failed_attempts / attempts if attempts else 0.0,
        attempts_per_failed_request=failed_attempts / failures if failures else 0.0,
        load_amplification=attempts / (attempts - retries) if attempts > retries else 1.0,
        note="",
    )
    return _with_note(amplification)


def _with_note(item: Amplification) -> Amplification:
    if not item.retries:
        note = "The mesh retried nothing, so the internal and the user-visible failures are the same requests."
    else:
        note = (
            f"{item.retries:,.0f} retries made {item.failed_attempts:,.0f} failed attempts out of {item.user_visible_failures:,} "
            f"failed requests. The budget is charged on the user-visible rate ({item.user_visible_error_rate * 100:.2f}%), "
            "not on the attempts."
        )
    return Amplification(**{**asdict(item), "note": note})
