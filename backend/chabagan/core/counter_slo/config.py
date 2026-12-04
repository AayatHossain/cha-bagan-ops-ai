"""What each counter SLO counts, from the counter_slos section of config/slo.yaml."""
from dataclasses import dataclass
from datetime import timedelta

from chabagan.core.errors import ConfigError

AVAILABILITY, LATENCY = "availability", "latency"
OCCURRENCES, TIMESLICES = "occurrences", "timeslices"


@dataclass(frozen=True)
class SeriesMatch:
    name: str
    match: dict[str, str]  # labels a series must carry, with these values
    only_bad: bool = False  # the series counts failures only (its successes are counted elsewhere)

    def selects(self, name: str, labels: dict[str, str]) -> bool:
        return name == self.name and all(labels.get(key) == value for key, value in self.match.items())


@dataclass(frozen=True)
class CounterSli:
    id: str
    kind: str  # AVAILABILITY or LATENCY
    objective: float
    series: tuple[SeriesMatch, ...] = ()  # availability: the request counters
    bad_label: str = ""  # availability: the label that says a request failed
    bad_pattern: str = ""  # availability: a failure when that label matches this pattern
    skip_breakdowns: tuple[str, ...] = ()  # a series carrying one of these labels repeats requests counted elsewhere
    per_label: str | None = None  # one SLO per value of this label (for example per merchant)
    bucket: SeriesMatch | None = None  # latency: the histogram bucket of good (fast enough) requests
    count: SeriesMatch | None = None  # latency: all requests
    service: str = ""  # the service an incident from this SLO is about

    def __post_init__(self):
        if self.kind not in (AVAILABILITY, LATENCY):
            raise ConfigError(f"counter SLO {self.id}: kind must be availability or latency")
        if not 0 < self.objective < 1:
            raise ConfigError(f"counter SLO {self.id}: objective must be between 0 and 1")
        if self.kind == AVAILABILITY and not (self.series and self.bad_label and self.bad_pattern):
            raise ConfigError(f"counter SLO {self.id}: availability needs series, bad_label and bad_pattern")
        if self.kind == LATENCY and not (self.bucket and self.count):
            raise ConfigError(f"counter SLO {self.id}: latency needs bucket and count")

    @property
    def allowed_error_rate(self) -> float:
        return 1 - self.objective


@dataclass(frozen=True)
class Window:
    long: timedelta
    short: timedelta
    factor: float


@dataclass(frozen=True)
class CounterSlos:
    slis: tuple[CounterSli, ...]
    early_warning: Window | None = None  # fast burn in short windows only: a warning, never a page
    min_requests_per_window: int = 50  # the low-traffic guard
    budgeting_method: str = OCCURRENCES
    timeslice_good_ratio: float = 0.999
    incident_slis: tuple[str, ...] = ()  # the SLOs whose burn opens an incident
    incident_lookback: timedelta = timedelta(hours=2)

    def __post_init__(self):
        if self.budgeting_method not in (OCCURRENCES, TIMESLICES):
            raise ConfigError("counter_slos.budgeting_method must be occurrences or timeslices")
