"""From a counter SLO report and its analysis to the records an incident keeps.

Part II incidents use the same records as Part I (indicator, finding, cause,
blast radius), so confirming, planning, the safety gate and the history work
the same for both kinds of data.
"""
from dataclasses import dataclass
from datetime import datetime

from chabagan.core.counter_attribution.analyse import ATTRIBUTED, CounterAnalysis
from chabagan.core.counter_attribution.catalog import SLOW
from chabagan.core.counter_slo.config import CounterSlos
from chabagan.core.counter_slo.evaluate import SloResult
from chabagan.core.incidents.records import duration_text, timestamp
from chabagan.core.slo_config import BurnTier

URGENCY = {"page": 0, "ticket": 1, "warning": 2, "no-data": 3}
SOURCE_KINDS = {"git": "commit", "k8s_audit": "kubectl", "feature_flag": "flag", "gitops": "sync"}


@dataclass(frozen=True)
class CounterDetection:
    opens: bool
    service: str
    notify: str | None
    reason: str
    lead: SloResult | None
    onset: datetime | None


def detect(results: list[SloResult], slos: CounterSlos, end: datetime) -> CounterDetection:
    """An incident opens when a service-level SLO in incident_slis is burning at the end of the data."""
    burning = [item for item in results if item.sli_id in slos.incident_slis and item.label is None and item.status in URGENCY]
    if not burning:
        return CounterDetection(False, "", None, "No incident SLO is burning at the end of the data.", None, None)
    lead = min(burning, key=lambda item: URGENCY[item.status])
    starts = [start for item in burning for start in item.burn_starts if start >= end - slos.incident_lookback]
    active = [alert for alert in lead.alerts if alert.end is None and alert.action != "no-data"]
    what = ", ".join(sorted({alert.name for alert in active})) or lead.status
    reason = f"{lead.sli_id} is burning its budget ({what} at the end of the data). The failures began at {timestamp(min(starts)) if starts else 'an unknown time'}."
    notify = "page" if lead.status == "page" else "ticket"
    return CounterDetection(True, _service(lead, slos), notify, reason, lead, min(starts) if starts else None)


def indicator_record(lead: SloResult, analysis: CounterAnalysis, ladder: tuple[BurnTier, ...]) -> dict:
    failed = sum(failure.count for failure in analysis.failures if failure.reporter != "destination") or lead.bad
    tiers = {f"tier {tier.tier}": tier for tier in ladder}
    fired = [alert for alert in lead.alerts if alert.end is None and alert.name in tiers]
    return {
        "objective": lead.objective,
        "measured_at": lead.sli_id,
        "user_visible_errors": int(failed),
        "user_visible_total": int(lead.total),
        "error_rate": lead.error_rate,
        "raw_error_rate": lead.error_rate,
        "burn_rate": max(lead.burn_now.values(), default=0.0),
        "exclusions": [],
        "fired_tiers": [
            {"tier": tiers[alert.name].tier, "action": tiers[alert.name].action, "factor": tiers[alert.name].factor,
             "long": duration_text(tiers[alert.name].long_window), "short": duration_text(tiers[alert.name].short_window),
             "long_burn": lead.burn_now.get(alert.name, 0.0), "short_burn": lead.burn_now.get(alert.name, 0.0)}
            for alert in fired
        ],
        "budget": {"budget_requests": lead.total * (1 - lead.objective), "consumed_requests": lead.bad,
                   "consumed_fraction": lead.budget_consumed, "remaining_fraction": max(0.0, 1 - lead.budget_consumed)},
        "metric_path_agrees": None,
        "source": "counters",
    }


def finding_record(analysis: CounterAnalysis, service: str) -> dict:
    """The analysis in the shape of a Part I finding, plus what only Part II has: the suspects and the sources searched."""
    cause = cause_record(analysis)
    return {
        "summary": analysis.summary,
        "verdict": "attributed" if analysis.verdict == ATTRIBUTED else "needs_review",
        "analysis_verdict": analysis.verdict,
        "mode": analysis.mode,
        "mode_title": analysis.title,
        "caller": analysis.caller or service,
        "upstream": analysis.upstream,
        "subset": None,
        "pod": None,
        "canary_route": None,
        "population": "user_visible",
        "failed": int(sum(failure.count for failure in analysis.failures if failure.reporter != "destination")),
        "total": None,
        "cause": cause,
        "candidates": [_change_record(item.change, [{"field": item.change.field, "previous": item.change.previous, "current": item.change.current}])
                       for item in analysis.suspects if item.verdict != "ruled_out" and (cause is None or item.change.id != cause["change_event"])],
        "evidence": [{**item, "distinguishing": index == 0} for index, item in enumerate(analysis.evidence)],
        "ruled_out": [{"alternative": f"{item.change.source} {item.change.id} ({item.change.target})", "reason": item.reasons[0]}
                      for item in analysis.suspects if item.verdict == "ruled_out" and not item.reasons[0].startswith("a read")],
        "unknowns": [],
        "missing": analysis.missing,
        "review_reason": None if analysis.verdict == ATTRIBUTED else analysis.summary,
        "narrative": None,
        "intent": None,
        "checks_failed": [],
        "discriminator": analysis.discriminator,
        "dependency": analysis.dependency,
        "sources_searched": analysis.sources_searched,
        "suspects": [_suspect_record(item) for item in analysis.suspects],
        "affected_callers": analysis.affected_callers,
        "slow_routes": analysis.slow_routes,
        "alert_storm": analysis.alert_storm,
        "injections": analysis.injections,
    }


def cause_record(analysis: CounterAnalysis) -> dict | None:
    if analysis.verdict != ATTRIBUTED or analysis.cause is None:
        return None
    return _change_record(analysis.cause.change, analysis.cause_fields)


def blast_radius(analysis: CounterAnalysis, indicator: dict, service: str) -> dict:
    """As narrow as the evidence allows: the routes seen slow, or the calls from the affected callers to the upstream."""
    callers = analysis.affected_callers or [service]
    if analysis.mode == SLOW and analysis.slow_routes:
        scope, name = "route", ", ".join(analysis.slow_routes)
    else:
        scope, name = "dependency", f"{', '.join(callers)} calling {analysis.upstream}"
    return {
        "scope": scope, "scope_name": name, "services": callers, "called_dependency": analysis.upstream,
        "routes": [{"route": route, "failed": 0, "total": 0} for route in analysis.slow_routes],
        "user_visible_failures": indicator["user_visible_errors"], "user_visible_requests": indicator["user_visible_total"],
        "user_visible_error_rate": indicator["error_rate"], "left_out": [],
    }


def _change_record(change, fields: list[dict]) -> dict:
    kind, _, name = (change.target or "Unknown/unknown").partition("/")
    return {
        "object": change.target,
        "object_kind": kind,
        "object_name": name,
        "change_event": change.id,
        "change_kind": SOURCE_KINDS.get(change.source, change.source),
        "source": change.source,
        "repository": change.details.get("repo"),
        "author": change.actor,
        "message": change.message,
        "is_emergency": bool(change.details.get("is_emergency")),
        "committed_at": timestamp(change.at),
        "effective_at": timestamp(change.at),
        "fields": [{"field": item["field"], "previous_value": item["previous"], "current_value": item["current"], "revision_id": None}
                   for item in fields if item.get("field")],
    }


def _suspect_record(item) -> dict:
    author = item.authorship
    return {
        "change": item.change.id, "source": item.change.source, "target": item.change.target, "field": item.change.field,
        "previous": item.change.previous, "current": item.change.current, "at": timestamp(item.change.at),
        "verdict": item.verdict, "reasons": list(item.reasons),
        "author": author.author, "author_kind": author.author_kind, "merged_by": author.merged_by,
        "merged_by_kind": author.merged_by_kind, "signed": author.signed, "squash": author.squash, "via": author.via,
        "emergency": author.emergency, "change_record": author.change_record,
    }


def _service(result: SloResult, slos: CounterSlos) -> str:
    return next((sli.service for sli in slos.slis if sli.id == result.sli_id and sli.service), result.sli_id)
