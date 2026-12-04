"""Plain snapshots of what a stage found, stored inside history events.

An event keeps what was known when it was written. Reading an incident
later never recomputes it, and never calls the model again.
"""
from datetime import datetime, timedelta

from chabagan.core.attribution.changes import Change
from chabagan.core.attribution.finding import Cause, Finding
from chabagan.core.attribution.attribute import ServiceAttribution
from chabagan.core.observe import ServiceObservation


def indicator_record(observation: ServiceObservation) -> dict:
    indicator, budget = observation.indicator, observation.budget
    path = observation.metric_path
    return {
        "objective": observation.slo.objective,
        "measured_at": observation.slo.measured_at,
        "user_visible_errors": indicator.user_visible_errors,
        "user_visible_total": indicator.user_visible_total,
        "error_rate": indicator.error_rate,
        "raw_error_rate": indicator.raw_error_rate,
        "burn_rate": observation.burn_rate,
        "exclusions": [
            {"rule": effect.rule_id, "enabled": effect.enabled, "removed": effect.matched, "removed_errors": effect.matched_errors}
            for effect in indicator.exclusions
        ],
        "fired_tiers": [
            {
                "tier": result.tier.tier,
                "action": result.tier.action,
                "factor": result.tier.factor,
                "long": duration_text(result.tier.long_window),
                "short": duration_text(result.tier.short_window),
                "long_burn": result.long.burn_rate,
                "short_burn": result.short.burn_rate,
            }
            for result in observation.fired_tiers
        ],
        "budget": {
            "budget_requests": budget.budget_requests,
            "consumed_requests": budget.consumed_requests,
            "consumed_fraction": budget.consumed_fraction,
            "remaining_fraction": budget.remaining_fraction,
        },
        "metric_path_agrees": path.agrees if path else None,
    }


def reasoning_record(attribution: ServiceAttribution) -> dict:
    trace = attribution.reasoning
    return {"reasoner": trace.reasoner, "model": trace.model, "failure": attribution.reasoning_failure}


def finding_record(finding: Finding) -> dict:
    proposal = finding.proposal
    return {
        "summary": finding.summary,
        "verdict": finding.verdict,
        "mode": finding.mode.id if finding.mode else None,
        "mode_title": finding.mode.title if finding.mode else None,
        "caller": finding.caller,
        "upstream": finding.upstream,
        "subset": finding.subset,
        "pod": finding.pod,
        "canary_route": finding.canary_route.route if finding.canary_route else None,
        "population": finding.affected.population,
        "failed": finding.affected.failed,
        "total": finding.affected.total,
        "cause": cause_record(finding.cause) if finding.cause else None,
        "candidates": [cause_record(candidate) for candidate in finding.candidates],
        "evidence": [
            {"kind": item.kind, "record_id": item.record_id, "shows": item.shows, "distinguishing": item.distinguishing}
            for item in finding.evidence
        ],
        "ruled_out": [{"alternative": item.alternative, "reason": item.reason} for item in finding.ruled_out],
        "unknowns": list(finding.unknowns),
        "missing": list(finding.missing),
        "review_reason": finding.review_reason,
        "narrative": proposal.narrative if proposal else None,
        "intent": {"reading": proposal.intent.reading, "reason": proposal.intent.reason} if proposal and proposal.intent else None,
        "checks_failed": [check.detail for check in finding.checks if not check.passed],
    }


def cause_record(cause: Cause) -> dict:
    return {**change_record(cause.change), "fields": [field_record(field) for field in cause.fields]}


def change_record(change: Change) -> dict:
    return {
        "object": change.object_ref,
        "object_kind": change.object_kind,
        "object_name": change.object_name,
        "change_event": change.id,
        "change_kind": change.kind,
        "repository": change.repository,
        "author": change.author,
        "message": change.message,
        "is_emergency": change.is_emergency,
        "committed_at": timestamp(change.committed_at),
        "effective_at": timestamp(change.effective_at),
    }


def field_record(field) -> dict:
    return {
        "field": field.field,
        "previous_value": field.previous_value,
        "current_value": field.current_value,
        "revision_id": field.revision_id,
    }


def timestamp(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def duration_text(length: timedelta) -> str:
    """'5m', '6h' or '3d', the way the configuration writes a window."""
    minutes = int(length.total_seconds() // 60)
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"
