"""Alternatives the evidence rules out (R2: every attributed cause carries at least one).

Each check looks for evidence against one other explanation. It returns
nothing when the evidence does not speak, so an alternative is never called
"ruled out" just because nobody looked.
"""
from typing import Sequence

from chabagan.core.attribution.changes import Change, moved_the_harmful_way
from chabagan.core.attribution.failure_modes import (
    CONNECTION_TERMINATED,
    NO_HEALTHY_UPSTREAM,
    RATE_LIMITED,
    RETRY_EXHAUSTED,
    UPSTREAM_ERROR,
)
from chabagan.core.attribution.finding import Cause, Evidence, RuledOut
from chabagan.core.attribution.health import HealthFact, health_of
from chabagan.core.attribution.signals import SPAN, SignalGroup
from chabagan.core.excluded_traffic import ExcludedTraffic
from chabagan.core.indicator import Indicator
from chabagan.core.model import LogLine, MetricSeries, TraceSpan


def upstream_health(
    group: SignalGroup, metrics: Sequence[MetricSeries], logs: Sequence[LogLine], spans: Sequence[TraceSpan]
) -> list[RuledOut]:
    """Is the upstream really down, or is it fine and a limit turned the call away?"""
    upstream = group.upstream
    if not upstream or group.mode is UPSTREAM_ERROR:
        return []
    facts = health_of(upstream, metrics, logs, spans)
    healthy = [fact for fact in facts if fact.healthy]
    unhealthy = [fact for fact in facts if not fact.healthy]

    if group.mode is NO_HEALTHY_UPSTREAM:
        if not unhealthy:
            return []
        return [_from_facts(f"a limit turning calls away from a healthy {upstream}", unhealthy, f"so {upstream} is really down")]
    if healthy and not unhealthy:
        return [_from_facts(f"{upstream} is down or failing", healthy, f"so {upstream} is up and answering")]
    return []


def call_reached_upstream(group: SignalGroup) -> list[RuledOut]:
    """For an error the upstream answered itself: the mesh did not reject the call on the way."""
    spans = [signal for signal in group.of_kind(SPAN) if "SERVER span" in signal.shows]
    if group.mode is not UPSTREAM_ERROR or not spans:
        return []
    return [
        RuledOut(
            alternative=f"the mesh rejecting the call before it reached {group.upstream}",
            reason=f"{group.upstream}'s own SERVER span carries the error, so the call arrived and {group.upstream} answered it",
            evidence=tuple(Evidence(SPAN, signal.record_id, signal.shows) for signal in spans),
        )
    ]


def whole_service_failing(
    group: SignalGroup,
    service: str,
    indicator: Indicator,
    traffic: ExcludedTraffic,
    metrics: Sequence[MetricSeries],
    logs: Sequence[LogLine],
    spans: Sequence[TraceSpan],
) -> list[RuledOut]:
    """For a failure on one subset or one pod: the rest of the service is healthy."""
    alternative = f"{service} failing for all of its traffic"
    rest = f"{_percent(indicator.error_rate)} ({indicator.user_visible_errors:,} of {indicator.user_visible_total:,})"
    if group.subset:
        canary = traffic.canary
        return [
            RuledOut(
                alternative,
                f"user-visible requests outside the {group.subset} subset fail at {rest}, "
                f"while the {group.subset} subset fails at {_percent(canary.error_rate)} ({canary.errors:,} of {canary.requests:,})",
            )
        ]
    if group.mode is CONNECTION_TERMINATED and group.pod:
        healthy = [fact for fact in health_of(service, metrics, logs, spans) if fact.healthy and fact.kind != SPAN]
        if healthy:
            return [_from_facts(alternative, healthy, f"and the user-visible error rate is {rest}")]
    return []


def application_failing(group: SignalGroup, indicator: Indicator, spans: Sequence[TraceSpan]) -> list[RuledOut]:
    """For rate limiting: the 429 is the limiter's own answer, not a failure further in."""
    if group.mode is not RATE_LIMITED:
        return []
    rejected = [signal for signal in group.of_kind(SPAN) if not _has_children(signal.record_id, spans)]
    if not rejected:
        return []
    return [
        RuledOut(
            alternative="the application or its upstream failing",
            reason=(
                f"the 429 is {group.caller}'s own rate limiter answering: its span has no call below it. "
                f"Requests that were let through fail at {_percent(indicator.error_rate)} "
                f"({indicator.user_visible_errors:,} of {indicator.user_visible_total:,})"
            ),
            evidence=tuple(Evidence(SPAN, signal.record_id, signal.shows) for signal in rejected),
        )
    ]


def more_users_failing(group: SignalGroup, traffic: ExcludedTraffic) -> list[RuledOut]:
    """For retries: the extra failed attempts are the same requests again, not more users."""
    retries = traffic.retries
    failed_retries = retries.failed_attempts - retries.failed_requests
    if group.mode is not RETRY_EXHAUSTED or failed_retries <= 0:
        return []
    return [
        RuledOut(
            alternative="more users failing than the user-visible rate shows",
            reason=(
                f"{failed_retries:,} of the {retries.failed_attempts:,} failed attempts are retries of the same "
                f"{retries.failed_requests:,} requests, so users saw {retries.failed_requests:,} failures"
            ),
        )
    ]


def earlier_changes(cause: Cause, replaced: Sequence[Change], mode) -> list[RuledOut]:
    """An older change to the same field is not the cause: its value is no longer in effect."""
    ruled_out = []
    for change in replaced:
        for field in change.fields:
            if field.field not in {mine.field for mine in cause.fields}:
                continue
            safe = "" if moved_the_harmful_way(field, mode) else ", and it moved the value the safe way"
            ruled_out.append(
                RuledOut(
                    alternative=f"the earlier change {change.id} to the same field ({field.previous_value} → {field.current_value})",
                    reason=f"its value was replaced by {cause.label}{safe}",
                )
            )
    return ruled_out


def changes_off_the_call_path(off_path: Sequence[tuple[Change, str]], group: SignalGroup) -> list[RuledOut]:
    """A change that could produce the mode, but on an object named after another service."""
    path = " → ".join(part for part in (group.caller, group.upstream) if part)
    return [
        RuledOut(
            alternative=f"change {change.id} on {change.object_ref}",
            reason=f"it targets {target}, which is not on the failing call path {path}",
        )
        for change, target in off_path
    ]


def _from_facts(alternative: str, facts: Sequence[HealthFact], conclusion: str) -> RuledOut:
    return RuledOut(
        alternative=alternative,
        reason="; ".join(fact.shows for fact in facts) + f", {conclusion}",
        evidence=tuple(Evidence(fact.kind, fact.record_id, fact.shows) for fact in facts),
    )


def _has_children(span_record_id: str, spans: Sequence[TraceSpan]) -> bool:
    span = next((span for span in spans if span.id == span_record_id), None)
    return span is not None and any(
        other.trace_id == span.trace_id and other.parent_span_id == span.span_id for other in spans
    )


def _percent(ratio: float) -> str:
    return f"{ratio * 100:.2f}%"
