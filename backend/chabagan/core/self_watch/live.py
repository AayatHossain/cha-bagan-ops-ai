"""What the platform watches now, per service: the live dashboard's figures and alert 1's input (statement 14B).

A service's latest measurement is the window its newest incident was last
measured on: the window after the latest fix when one was verified, otherwise
the replayed telemetry that opened the incident. The figures are read from the
same evaluators the Observe stage uses (R1 for request rows, R8 for counters),
never recomputed another way.
"""
from dataclasses import dataclass
from typing import Iterable

from chabagan.core.burn_rate import TierResult
from chabagan.core.counter_slo.evaluate import SloResult, burn_by_minute
from chabagan.core.counter_slo.series import counts_for
from chabagan.core.incidents.incident import Incident
from chabagan.core.model import CounterSeries, Dataset
from chabagan.core.observe import ServiceObservation
from chabagan.core.slo_config import SloConfig

REQUESTS, COUNTERS = "requests", "counters"


@dataclass(frozen=True)
class Watched:
    service: str
    dataset_id: str
    incident_id: str
    incident_status: str
    measured: str  # "replay", or "after fix N"


@dataclass(frozen=True)
class TierReading:
    tier: int
    action: str  # page, ticket, ...
    factor: float  # the burn threshold of this tier
    long_window: str
    long_burn: float
    short_window: str
    short_burn: float
    fires: bool


@dataclass(frozen=True)
class ServiceReading:
    watched: Watched
    kind: str  # requests (Part I rows) or counters (Part II)
    sli: str | None  # the counter SLO and its label; None for request rows
    request_rate: float  # user-visible requests per second
    error_rate: float  # user-visible
    burn_rate: float
    budget_remaining: float  # 0 to 1
    tiers: tuple[TierReading, ...]
    excluded: tuple[tuple[str, int], ...]  # (rule id, requests it removed); empty for counters

    @property
    def page_tiers(self) -> tuple[TierReading, ...]:
        return tuple(tier for tier in self.tiers if tier.action == "page")


def watched_services(incidents: Iterable[Incident]) -> list[Watched]:
    """The newest incident per service, and the window it was last measured on."""
    newest: dict[str, Incident] = {}
    for incident in incidents:
        if incident.service not in newest or incident.opened_at > newest[incident.service].opened_at:
            newest[incident.service] = incident
    return [_watched(newest[service]) for service in sorted(newest)]


def _watched(incident: Incident) -> Watched:
    if incident.verifications:
        last = incident.verifications[-1]
        return Watched(incident.service, last["dataset_id"], incident.id, incident.status.value, f"after fix {last['number']}")
    return Watched(incident.service, incident.dataset_id, incident.id, incident.status.value, "replay")


def request_reading(watched: Watched, observation: ServiceObservation) -> ServiceReading:
    """Part I: the R1 observation of the service, as the Observe stage shows it."""
    indicator, budget = observation.indicator, observation.budget
    return ServiceReading(
        watched=watched,
        kind=REQUESTS,
        sli=None,
        request_rate=budget.requests_per_second,
        error_rate=indicator.error_rate,
        burn_rate=observation.burn_rate,
        budget_remaining=budget.remaining_fraction,
        tiers=tuple(_tier(result) for result in observation.tiers),
        excluded=tuple((effect.rule_id, effect.matched) for effect in indicator.exclusions if effect.enabled),
    )


def counter_readings(watched: Watched, dataset: Dataset, results: list[SloResult], series: list[CounterSeries], config: SloConfig) -> list[ServiceReading]:
    """Part II: each counter SLO at the end of its data, as the R8 evaluator judged it."""
    seconds = (dataset.window_end - dataset.window_start).total_seconds()
    readings = []
    for result in results:
        sli = next(item for item in config.counter_slos.slis if item.id == result.sli_id)
        if sli.service and sli.service != watched.service:
            continue
        counts = next((item for item in counts_for(sli, series) if item.label == result.label), None)
        tiers = tuple(_counter_tier(tier, result, sli, counts, config, series) for tier in config.burn_rate_ladder)
        readings.append(ServiceReading(
            watched=watched,
            kind=COUNTERS,
            sli=result.sli_id + (f" · {result.label}" if result.label else ""),
            request_rate=result.total / seconds if seconds > 0 else 0.0,
            error_rate=result.error_rate,
            burn_rate=max((tier.long_burn for tier in tiers), default=0.0),
            budget_remaining=max(0.0, 1 - result.budget_consumed),
            tiers=tiers,
            excluded=(),
        ))
    return readings


def _tier(result: TierResult) -> TierReading:
    return TierReading(result.tier.tier, result.tier.action, result.tier.factor, _duration(result.long.window), result.long.burn_rate,
                       _duration(result.short.window), result.short.burn_rate, result.fires)


def _counter_tier(tier, result: SloResult, sli, counts, config: SloConfig, series) -> TierReading:
    step = series[0].step_seconds
    short = burn_by_minute(sli, counts, config.counter_slos, step, tier.short_window)[-1] if counts and counts.total else 0.0
    name = f"tier {tier.tier}"
    # Firing is the evaluator's own answer at the end of the data, low-traffic guard and scrape gaps included.
    fires = any(alert.name == name and alert.end is None for alert in result.alerts)
    return TierReading(tier.tier, tier.action, tier.factor, _duration(tier.long_window), result.burn_now.get(name, 0.0),
                       _duration(tier.short_window), round(short, 2), fires)


def _duration(length) -> str:
    minutes = int(length.total_seconds() // 60)
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)}d"
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"
