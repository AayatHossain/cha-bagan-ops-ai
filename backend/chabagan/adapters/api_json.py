"""Turns domain results into the JSON the API returns.

The API's shape is decided here, so the domain records can change without
breaking the frontend, and the other way round.
"""
from datetime import datetime, timedelta, timezone

from chabagan.core.burn_rate import TierResult, WindowBurn
from chabagan.core.excluded_traffic import CounterCheck, ExcludedTraffic
from chabagan.core.metric_indicator import MetricPath
from chabagan.core.model import Dataset, MetricSeries
from chabagan.core.observe import ObserveReport, ServiceObservation, UnmeasuredService
from chabagan.core.slo_config import SloConfig


def dataset_to_json(dataset: Dataset) -> dict:
    return {
        "id": dataset.id,
        "scenario": dataset.scenario,
        "reading": dataset.reading,
        "title": dataset.title,
        "window_start": timestamp(dataset.window_start),
        "window_end": timestamp(dataset.window_end),
    }


def config_to_json(config: SloConfig) -> dict:
    return {
        "services": [
            {
                "service": slo.service,
                "edge_path": slo.edge_path,
                "measured_at": slo.measured_at,
                "objective": slo.objective,
                "window_days": slo.window_days,
            }
            for slo in config.services
        ],
        "exclusions": [
            {
                "id": rule.id,
                "enabled": rule.enabled,
                "match": rule.describe(),
                "counters": rule.counters.describe() if rule.counters else None,
            }
            for rule in config.exclusions
        ],
        "burn_rate_ladder": [
            {
                "tier": tier.tier,
                "long": _duration(tier.long_window),
                "short": _duration(tier.short_window),
                "factor": tier.factor,
                "action": tier.action,
            }
            for tier in config.burn_rate_ladder
        ],
        "missing_history": config.missing_history,
        "display_utc_offset": config.display_utc_offset,
    }


def report_to_json(report: ObserveReport) -> dict:
    return {
        "dataset": dataset_to_json(report.dataset),
        "evaluated_at": timestamp(report.evaluated_at),
        "missing_history": report.missing_history,
        "display_utc_offset": report.display_utc_offset,
        "services": [_service(observation) for observation in report.services],
        "other_services": [_unmeasured_service(service) for service in report.other_services],
    }


def _service(observation: ServiceObservation) -> dict:
    slo, indicator, budget = observation.slo, observation.indicator, observation.budget
    fired = observation.fired_tiers
    return {
        "service": slo.service,
        "measured_at": slo.measured_at,
        "objective": slo.objective,
        "window_days": slo.window_days,
        "has_data": observation.has_data,
        "indicator": {
            "total_requests": indicator.total_requests,
            "raw_errors": indicator.raw_errors,
            "raw_error_rate": indicator.raw_error_rate,
            "user_visible_total": indicator.user_visible_total,
            "user_visible_errors": indicator.user_visible_errors,
            "user_visible_error_rate": indicator.error_rate,
            "success_ratio": indicator.success_ratio,
            "exclusions": [
                {
                    "id": effect.rule_id,
                    "enabled": effect.enabled,
                    "match": effect.description,
                    "matched": effect.matched,
                    "matched_errors": effect.matched_errors,
                    "error_rate_without": effect.error_rate_without,
                }
                for effect in indicator.exclusions
            ],
        },
        "excluded_traffic": _excluded_traffic(observation.excluded_traffic, observation.retry_counters),
        "error_budget": {
            "allowed_error_rate": budget.allowed_error_rate,
            "requests_per_second": budget.requests_per_second,
            "budget_requests": budget.budget_requests,
            "consumed_requests": budget.consumed_requests,
            "consumed_fraction": budget.consumed_fraction,
            "remaining_fraction": budget.remaining_fraction,
        },
        "burn": {
            "burn_rate": observation.burn_rate,
            "burning": observation.burning,
            "fired_tiers": [result.tier.tier for result in fired],
            # The lowest-numbered tier is the most urgent one.
            "action": fired[0].tier.action if fired else None,
            "tiers": [_tier(result) for result in observation.tiers],
        },
        "metric_path": _metric_path(observation.metric_path),
    }


def _metric_path(path: MetricPath | None) -> dict | None:
    """The indicator read from the counters alone, figure by figure beside the request rows."""
    if path is None:
        return None
    indicator = path.indicator
    return {
        "agrees": path.agrees,
        "user_visible_total": indicator.user_visible_total,
        "user_visible_errors": indicator.user_visible_errors,
        "user_visible_error_rate": indicator.error_rate,
        "figures": [
            {
                "name": figure.name,
                "from_requests": figure.from_requests,
                "from_counters": figure.from_counters,
                "series_ids": list(figure.series_ids),
                "agrees": figure.agrees,
            }
            for figure in path.figures
        ],
        "rules": [
            {"id": reading.rule.id, "counters": reading.rule.counters.describe() if reading.rule.counters else None}
            for reading in path.rules
        ],
        "notes": list(path.notes),
    }


def _excluded_traffic(traffic: ExcludedTraffic, retry_counters: tuple[CounterCheck, ...]) -> dict:
    canary, shedding, retries = traffic.canary, traffic.shedding, traffic.retries
    return {
        "canary": {"requests": canary.requests, "errors": canary.errors, "error_rate": canary.error_rate},
        "shedding": {"requests": shedding.requests, "shed": shedding.shed, "shed_rate": shedding.shed_rate},
        "retries": {
            "attempts": retries.attempts,
            "retries": retries.retries,
            "failed_attempts": retries.failed_attempts,
            "failed_requests": retries.failed_requests,
            "failed_attempt_rate": retries.failed_attempt_rate,
            "attempts_per_failed_request": retries.attempts_per_failed_request,
            "load_amplification": retries.load_amplification,
            "counters": [
                {
                    "name": check.name,
                    "series_ids": list(check.series_ids),
                    "value": check.value,
                    "counted_from_requests": check.counted_from_requests,
                    "agrees": check.agrees,
                }
                for check in retry_counters
            ],
        },
    }


def _unmeasured_service(service: UnmeasuredService) -> dict:
    return {
        "service": service.service,
        "owner": service.owner,
        "edge_path": service.edge_path,
        "requests": service.requests,
        "internal_metrics": [_metric(series) for series in service.internal_metrics],
    }


def _metric(series: MetricSeries) -> dict:
    return {"id": series.id, "name": series.name, "labels": dict(series.labels), "value": series.value}


def _tier(result: TierResult) -> dict:
    return {
        "tier": result.tier.tier,
        "factor": result.tier.factor,
        "action": result.tier.action,
        "long": _window(result.long),
        "short": _window(result.short),
        "fires": result.fires,
        "short_window_alone_fires": result.short_window_alone_fires,
    }


def _window(burn: WindowBurn) -> dict:
    return {
        "window": _duration(burn.window),
        "requests": burn.requests,
        "errors": burn.errors,
        "coverage": burn.coverage,
        "burn_rate": burn.burn_rate,
    }


def timestamp(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).isoformat() if moment else None


def _duration(length: timedelta) -> str:
    """A timedelta as '5m', '6h' or '3d', the way the configuration writes it."""
    minutes = int(length.total_seconds() // 60)
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def counter_report_to_json(report) -> dict:
    return {
        "dataset": dataset_to_json(report.dataset),
        "evaluated_at": timestamp(report.evaluated_at),
        "results": [
            {
                "sli_id": result.sli_id,
                "label": result.label,
                "kind": result.kind,
                "objective": result.objective,
                "budgeting": result.budgeting,
                "total": result.total,
                "bad": result.bad,
                "error_rate": result.error_rate,
                "budget_consumed": result.budget_consumed,
                "status": result.status,
                "burn_now": result.burn_now,
                "onset": timestamp(result.onset),
                "guarded_minutes": result.guarded_minutes,
                "resets": result.resets,
                "series_ids": list(result.series_ids),
                "alerts": [
                    {"name": alert.name, "action": alert.action, "start": timestamp(alert.start), "end": timestamp(alert.end)}
                    for alert in result.alerts
                ],
            }
            for result in report.results
        ],
    }


def counter_analysis_to_json(analysis) -> dict:
    """The Part II attribution: verdict, ranked suspects with authorship, evidence, what is missing, the sources searched."""
    from chabagan.core.counter_attribution.incident import cause_record, _suspect_record  # noqa: PLC0415 - shared record shapes
    return {
        "verdict": analysis.verdict,
        "mode": analysis.mode,
        "title": analysis.title,
        "summary": analysis.summary,
        "onset": timestamp(analysis.onset),
        "caller": analysis.caller,
        "upstream": analysis.upstream,
        "cause": cause_record(analysis),
        "dependency": analysis.dependency,
        "discriminator": analysis.discriminator,
        "failures": [{"series_id": item.series_id, "reporter": item.reporter, "caller": item.caller, "upstream": item.upstream,
                      "code": item.code, "flag": item.flag, "count": item.count} for item in analysis.failures],
        "counters": [{"name": item.name, "during": item.during, "before": item.before, "collected": item.collected,
                      "rising": item.rising, "level": item.level} for item in analysis.readings.values()],
        "suspects": [_suspect_record(item) for item in analysis.suspects],
        "evidence": analysis.evidence,
        "missing": analysis.missing,
        "sources_searched": analysis.sources_searched,
        "injections": analysis.injections,
        "affected_callers": analysis.affected_callers,
        "slow_routes": analysis.slow_routes,
        "alert_storm": analysis.alert_storm,
    }
