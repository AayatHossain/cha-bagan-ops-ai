"""The Observe stage (R1): is the SLO actually burning?

For each service on the edge request path it produces the user-visible
indicator with its exclusions, the error budget, the burn-rate ladder, and
the health of the traffic the indicator leaves out. Every other service in
the directory is listed with the internal metrics the dataset holds for it.
Everything is computed from stored requests and the current configuration,
so a configuration change shows up on the next call without re-ingesting.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from chabagan.core.burn_rate import TierResult, evaluate_ladder
from chabagan.core.error_budget import ErrorBudget, compute_error_budget
from chabagan.core.excluded_traffic import (
    CounterCheck,
    ExcludedTraffic,
    check_retry_counters,
    summarise_excluded_traffic,
)
from chabagan.core.indicator import Indicator, compute_indicator, user_visible
from chabagan.core.metric_indicator import MetricPath, read_metric_path
from chabagan.core.model import Dataset, MetricSeries
from chabagan.core.ports import MetricsQuery
from chabagan.core.slo_config import ServiceSlo, SloConfig


@dataclass(frozen=True)
class ServiceObservation:
    slo: ServiceSlo
    indicator: Indicator
    excluded_traffic: ExcludedTraffic
    retry_counters: tuple[CounterCheck, ...]  # the mesh's own counters, beside our retry figures
    budget: ErrorBudget
    burn_rate: float  # over all stored data inside the budget window
    tiers: tuple[TierResult, ...]
    metric_path: MetricPath | None  # the same indicator from the counters alone; None when none name the service

    @property
    def has_data(self) -> bool:
        """False when no request is stored for the service: nothing can be said about its health."""
        return self.indicator.total_requests > 0

    @property
    def fired_tiers(self) -> tuple[TierResult, ...]:
        return tuple(result for result in self.tiers if result.fires)

    @property
    def burning(self) -> bool:
        return bool(self.fired_tiers)


@dataclass(frozen=True)
class UnmeasuredService:
    """A service in the directory that gets no user-visible indicator in this report."""

    service: str
    owner: str
    edge_path: bool
    requests: int  # request observations stored for it
    internal_metrics: tuple[MetricSeries, ...]


@dataclass(frozen=True)
class ObserveReport:
    dataset: Dataset
    evaluated_at: datetime
    missing_history: str
    display_utc_offset: str
    services: tuple[ServiceObservation, ...]
    other_services: tuple[UnmeasuredService, ...]


def observe(dataset: Dataset, config: SloConfig, metrics: MetricsQuery) -> ObserveReport:
    # A replayed dataset is judged at the moment its telemetry ends.
    evaluated_at = dataset.window_end

    # Services off the edge request path have no user-visible indicator.
    edge_services = [slo for slo in config.services if slo.edge_path]
    metric_series = metrics.metric_series(dataset.id)

    return ObserveReport(
        dataset=dataset,
        evaluated_at=evaluated_at,
        missing_history=config.missing_history,
        display_utc_offset=config.display_utc_offset,
        services=tuple(
            _observe_service(slo, dataset, config, metrics, metric_series, evaluated_at) for slo in edge_services
        ),
        other_services=_unmeasured_services(dataset, config, metrics, metric_series),
    )


def _observe_service(
    slo: ServiceSlo,
    dataset: Dataset,
    config: SloConfig,
    metrics: MetricsQuery,
    metric_series: list[MetricSeries],
    evaluated_at: datetime,
) -> ServiceObservation:
    budget_window = timedelta(days=slo.window_days)
    budget_start = evaluated_at - budget_window
    requests = metrics.request_observations(dataset.id, slo.service, budget_start, evaluated_at)

    indicator = compute_indicator(requests, config.exclusions)
    excluded_traffic = summarise_excluded_traffic(requests)
    data_start = max(dataset.window_start, budget_start)

    return ServiceObservation(
        slo=slo,
        indicator=indicator,
        excluded_traffic=excluded_traffic,
        retry_counters=check_retry_counters(excluded_traffic.retries, metric_series, slo.service),
        budget=compute_error_budget(
            user_visible_total=indicator.user_visible_total,
            user_visible_errors=indicator.user_visible_errors,
            observed=evaluated_at - data_start,
            budget_window=budget_window,
            allowed_error_rate=slo.allowed_error_rate,
        ),
        burn_rate=indicator.error_rate / slo.allowed_error_rate,
        tiers=evaluate_ladder(
            requests=user_visible(requests, config.exclusions),
            ladder=config.burn_rate_ladder,
            allowed_error_rate=slo.allowed_error_rate,
            evaluated_at=evaluated_at,
            data_start=data_start,
            missing_history=config.missing_history,
        ),
        metric_path=(
            read_metric_path(slo, config.exclusions, config.metric_path, metric_series, indicator)
            if config.metric_path
            else None
        ),
    )


def _unmeasured_services(
    dataset: Dataset, config: SloConfig, metrics: MetricsQuery, metric_series: list[MetricSeries]
) -> tuple[UnmeasuredService, ...]:
    """Every service in the directory without an indicator above.

    It is either off the edge request path, or it has no request data or no
    objective. It is reported on the internal metrics that name it instead.
    """
    measured = {slo.service for slo in config.services if slo.edge_path}
    configured_off_path = {slo.service for slo in config.services if not slo.edge_path}
    request_counts = metrics.request_counts(dataset.id)

    return tuple(
        UnmeasuredService(
            service=entry.id,
            owner=entry.owner,
            # The SLO configuration can take a service off the edge path.
            edge_path=entry.edge_path and entry.id not in configured_off_path,
            requests=request_counts.get(entry.id, 0),
            internal_metrics=tuple(series for series in metric_series if series.names_service(entry.id)),
        )
        for entry in metrics.service_directory(dataset.id)
        if entry.id not in measured
    )
