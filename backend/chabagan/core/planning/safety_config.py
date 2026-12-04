"""The rules for when the platform may act on its own (Decision 3), and when a fix counts as a recovery. From config/safety.yaml."""
import re
from dataclasses import dataclass
from datetime import timedelta

from chabagan.core.errors import ConfigError


@dataclass(frozen=True)
class SafetyConfig:
    human_change_hold: timedelta  # a human's change younger than this is never reverted automatically
    emergency_pattern: str  # a commit message matching this is a declared emergency
    machine_principal_pattern: str  # authors matching this are bots or service accounts, not humans
    idempotent_routes: tuple[str, ...]  # routes whose requests are safe to send twice (patterns)
    recovered_below_burn_rate: float = 1.0  # after a fix, the indicator counts as recovered at or below this burn rate
    max_failed_verifications: int = 2  # this many fixes that did not recover the indicator, and the incident escalates
    symptom_window: timedelta = timedelta(minutes=5)  # the burn-rate window the symptom check reads (R12)
    symptom_hold: timedelta = timedelta(minutes=10)  # how long the burn must stay low before the symptom counts as resolved

    def __post_init__(self):
        for name in ("emergency_pattern", "machine_principal_pattern"):
            _check_pattern(getattr(self, name), name)
        for pattern in self.idempotent_routes:
            _check_pattern(pattern, "idempotent_routes")
        if self.human_change_hold <= timedelta(0):
            raise ConfigError("human_change_hold must be longer than zero")
        if self.recovered_below_burn_rate <= 0:
            raise ConfigError("recovered_below_burn_rate must be above zero")
        if self.symptom_window <= timedelta(0) or self.symptom_hold <= timedelta(0):
            raise ConfigError("symptom_window and symptom_hold must be longer than zero")
        if self.max_failed_verifications < 1:
            raise ConfigError("max_failed_verifications must be at least 1")

    def is_emergency(self, message: str, declared: bool) -> bool:
        return declared or bool(re.search(self.emergency_pattern, message or ""))

    def is_human(self, author: str | None) -> bool:
        return bool(author) and not re.search(self.machine_principal_pattern, author)

    def is_idempotent_route(self, route: str) -> bool:
        return any(re.search(pattern, route) for pattern in self.idempotent_routes)


def _check_pattern(pattern: str, name: str) -> None:
    try:
        re.compile(pattern)
    except re.error as problem:
        raise ConfigError(f"{name} is not a valid pattern: {problem}") from problem
