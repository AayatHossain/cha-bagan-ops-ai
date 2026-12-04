"""The SLO configuration as the domain sees it (R1).

Every number the Observe stage uses comes from these records, never from a
constant in the code. An adapter fills them from config/slo.yaml.
"""
import re
from dataclasses import dataclass
from datetime import timedelta

from chabagan.core.errors import ConfigError
from chabagan.core.exclusions import ExclusionRule

# How to treat the part of a burn-rate window that has no stored data
# (statement Section 17, item 5).
RATE_HELD = "rate_held"  # the observed error rate held for the whole window
CLEAN_PRIOR = "clean_prior"  # the missing part had the same traffic and no errors
MISSING_HISTORY_MODES = (RATE_HELD, CLEAN_PRIOR)

_UTC_OFFSET = re.compile(r"^[+-](0\d|1[0-4]):[0-5]\d$")  # for example +06:00


@dataclass(frozen=True)
class ServiceSlo:
    """The objective for one service."""

    service: str
    edge_path: bool  # only services on the edge request path have a user-visible indicator
    measured_at: str
    objective: float  # 0.999 means 99.9% of user-visible requests must succeed
    window_days: int  # error budget window

    def __post_init__(self):
        if not 0 < self.objective < 1:
            raise ConfigError(f"{self.service}: objective must be between 0 and 1, got {self.objective}")
        if self.window_days <= 0:
            raise ConfigError(f"{self.service}: window_days must be positive, got {self.window_days}")

    @property
    def allowed_error_rate(self) -> float:
        return 1 - self.objective


@dataclass(frozen=True)
class BurnTier:
    """One rung of the multi-window burn-rate ladder."""

    tier: int
    long_window: timedelta
    short_window: timedelta
    factor: float  # the tier fires when both windows burn at or above this
    action: str  # what a firing tier asks for, for example "page"

    def __post_init__(self):
        if self.factor <= 0:
            raise ConfigError(f"tier {self.tier}: factor must be positive, got {self.factor}")
        if self.short_window <= timedelta(0):
            raise ConfigError(f"tier {self.tier}: windows must be longer than zero")
        if self.short_window >= self.long_window:
            raise ConfigError(f"tier {self.tier}: the short window must be shorter than the long window")


@dataclass(frozen=True)
class MetricPathConfig:
    """Where the indicator is read on the metric path: the edge's labelled counters (Appendix A.3)."""

    requests_counter: str  # every user request the edge counted
    errors_counter: str  # the failed ones
    service_label: str  # the label naming the service the edge counted
    measured_at_label: str  # the label naming where it was counted
    workload_label: str  # the label naming the calling workload on the mesh's own counters


@dataclass(frozen=True)
class SloConfig:
    services: tuple[ServiceSlo, ...]
    exclusions: tuple[ExclusionRule, ...]
    burn_rate_ladder: tuple[BurnTier, ...]
    missing_history: str
    display_utc_offset: str  # timestamps are stored in UTC and shown in this offset
    metric_path: MetricPathConfig | None = None  # None: only the request rows are read
    counter_slos: "CounterSlos | None" = None  # Part II: SLOs read from one-minute counters

    def __post_init__(self):
        if not self.services:
            raise ConfigError("at least one service is required")
        if not self.burn_rate_ladder:
            raise ConfigError("the burn-rate ladder needs at least one tier, or nothing can ever fire")
        tier_numbers = [tier.tier for tier in self.burn_rate_ladder]
        if len(tier_numbers) != len(set(tier_numbers)):
            raise ConfigError("burn-rate tier numbers must be unique")
        if not _UTC_OFFSET.match(self.display_utc_offset):
            raise ConfigError(f"timezone display must look like +06:00, got '{self.display_utc_offset}'")
        if self.missing_history not in MISSING_HISTORY_MODES:
            raise ConfigError(
                f"missing_history must be one of {', '.join(MISSING_HISTORY_MODES)}, got '{self.missing_history}'"
            )
        rule_ids = [rule.id for rule in self.exclusions]
        if len(rule_ids) != len(set(rule_ids)):
            raise ConfigError("exclusion rule ids must be unique")
