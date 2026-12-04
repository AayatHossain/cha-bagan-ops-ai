"""The Attribute stage (R2): is the failing service the broken thing?

A reasoner (a language model, or the rule reader) is given the evidence
about each measured service and proposes what failed and which change did
it. The rules then check every proposal. A finding is attributed only when
the proposal passes each check: one change in the history can produce that
failure mode, a metric, a log line and a trace span support it, and at least
one other explanation is ruled out. Otherwise the platform declines, says
what is missing and asks for review.

So the model reads and explains; the rules decide. When the model cannot
answer, the rule reader steps in and the findings wait for a reviewer.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Sequence

from chabagan.core.attribution import ruled_out
from chabagan.core.attribution.changes import (
    Change,
    build_changes,
    fields_named_in_logs,
    fitting_changes,
    live_changes,
    replaced_changes,
    target_service,
)
from chabagan.core.attribution.failure_modes import CONTEXT_ONLY, RATE_LIMITED, RETRY_EXHAUSTED, counter_for
from chabagan.core.attribution.finding import (
    ATTRIBUTED,
    CANARY,
    MESH_SHED,
    NEEDS_REVIEW,
    RETRIES,
    UNSIZED,
    USER_VISIBLE,
    Affected,
    Cause,
    Check,
    Evidence,
    Finding,
    Onset,
    RuledOut,
)
from chabagan.core.attribution.reasoning import (
    EvidencePacket,
    Proposal,
    ReasoningResult,
    ReasoningTrace,
    ReasoningUnavailable,
    TrafficFacts,
)
from chabagan.core.attribution.review import Records, cause_checks, evidence_checks, read_proposal, records_of
from chabagan.core.attribution.rule_reasoner import RuleReasoner, rule_groups
from chabagan.core.attribution.signals import LOG, METRIC, SPAN, SignalGroup, is_error_level
from chabagan.core.indicator import user_visible
from chabagan.core.model import CanaryRoute, Dataset, LogLine, MetricSeries, RequestObservation, TraceSpan
from chabagan.core.observe import ObserveReport, ServiceObservation
from chabagan.core.ports import ChangeEvent, LogQuery, MetricsQuery, Reasoning, TraceQuery
from chabagan.core.slo_config import SloConfig

NOT_NEEDED = "not_needed"  # nothing failed, so no reasoner was asked


@dataclass(frozen=True)
class ServiceAttribution:
    service: str
    burning: bool
    findings: tuple[Finding, ...]
    reasoning: ReasoningTrace  # who read the evidence, what it was given and what it answered
    reasoning_failure: str | None  # why the configured reasoner could not answer, when the rule reader stepped in


@dataclass(frozen=True)
class AttributionReport:
    dataset: Dataset
    evaluated_at: datetime
    display_utc_offset: str
    services: tuple[ServiceAttribution, ...]
    # The stored records, so every evidence link can open the record itself.
    metric_series: tuple[MetricSeries, ...]
    log_lines: tuple[LogLine, ...]
    trace_spans: tuple[TraceSpan, ...]
    changes: tuple[Change, ...]


@dataclass(frozen=True)
class _Case:
    """Everything known about one service's failures, gathered once."""

    observation: ServiceObservation
    requests: Sequence[RequestObservation]
    visible: Sequence[RequestObservation]  # the requests the indicator counts
    metrics: Sequence[MetricSeries]
    logs: Sequence[LogLine]
    spans: Sequence[TraceSpan]
    changes: Sequence[Change]  # the whole history, oldest first
    live: Sequence[Change]  # the changes whose values are in effect
    services: Sequence[str]  # every service id in the directory
    canary_routes: Sequence[CanaryRoute]
    data_start: datetime
    evaluated_at: datetime

    @property
    def service(self) -> str:
        return self.observation.slo.service


@dataclass(frozen=True)
class _Population:
    """The requests a finding is about."""

    name: str
    failed: Sequence[RequestObservation]
    total: int


def attribute(
    report: ObserveReport,
    config: SloConfig,
    metrics: MetricsQuery,
    logs: LogQuery,
    traces: TraceQuery,
    change_events: ChangeEvent,
    reasoning: Reasoning | None = None,
) -> AttributionReport:
    reasoning = reasoning or RuleReasoner()
    dataset = report.dataset
    metric_series = metrics.metric_series(dataset.id)
    log_lines = logs.log_lines(dataset.id)
    spans = traces.trace_spans(dataset.id)
    changes = build_changes(
        change_events.config_revisions(dataset.id), change_events.remediation_attempts(dataset.id)
    )

    services = []
    for observation in report.services:
        if not observation.has_data:
            continue
        budget_start = report.evaluated_at - timedelta(days=observation.slo.window_days)
        requests = metrics.request_observations(dataset.id, observation.slo.service, budget_start, report.evaluated_at)
        case = _Case(
            observation=observation,
            requests=requests,
            visible=user_visible(requests, config.exclusions),
            metrics=metric_series,
            logs=log_lines,
            spans=spans,
            changes=changes,
            live=live_changes(changes, report.evaluated_at),
            services=[entry.id for entry in metrics.service_directory(dataset.id)],
            canary_routes=change_events.canary_routes(dataset.id),
            data_start=max(dataset.window_start, budget_start),
            evaluated_at=report.evaluated_at,
        )
        services.append(_attribute_service(case, reasoning))

    return AttributionReport(
        dataset=dataset,
        evaluated_at=report.evaluated_at,
        display_utc_offset=report.display_utc_offset,
        services=tuple(services),
        metric_series=tuple(metric_series),
        log_lines=tuple(log_lines),
        trace_spans=tuple(spans),
        changes=tuple(changes),
    )


def _attribute_service(case: _Case, reasoning: Reasoning) -> ServiceAttribution:
    """The main flow for one service: propose, check every proposal, then add what the proposals left out."""
    packet = _packet(case)
    groups = rule_groups(packet)
    result, failure = _propose(packet, groups, reasoning)
    records = records_of(packet)
    answered = () if failure is None else (_unavailable(failure),)

    findings = [_checked_finding(proposal, case, packet, records, groups, answered) for proposal in result.proposals]
    findings += _unreported_findings(findings, groups, case)
    findings = _with_unexplained_failures(findings, case)
    # The finding that explains the most failed requests comes first.
    findings.sort(key=lambda finding: -finding.affected.failed)
    return ServiceAttribution(
        service=case.service,
        burning=case.observation.burning,
        findings=tuple(findings),
        reasoning=result.trace,
        reasoning_failure=failure,
    )


def _packet(case: _Case) -> EvidencePacket:
    """The evidence a reasoner is given. It holds stored records and counts only, never the rules' answer."""
    observation = case.observation
    indicator, traffic = observation.indicator, observation.excluded_traffic
    return EvidencePacket(
        service=case.service,
        measured_at=observation.slo.measured_at,
        evaluated_at=case.evaluated_at,
        traffic=TrafficFacts(
            total_requests=indicator.total_requests,
            failed_requests=indicator.raw_errors,
            user_visible_requests=indicator.user_visible_total,
            user_visible_failed=indicator.user_visible_errors,
            canary_requests=traffic.canary.requests,
            canary_failed=traffic.canary.errors,
            shed_by_mesh=traffic.shedding.shed,
            retried_attempts=traffic.retries.retries,
            failed_first_attempts=traffic.retries.failed_requests,
        ),
        services=tuple(case.services),
        metrics=tuple(case.metrics),
        logs=tuple(case.logs),
        spans=tuple(case.spans),
        changes=tuple(case.changes),
        canary_routes=tuple(case.canary_routes),
    )


def _propose(
    packet: EvidencePacket, groups: Sequence[SignalGroup], reasoning: Reasoning
) -> tuple[ReasoningResult, str | None]:
    """Ask the configured reasoner. When it cannot answer, the rule reader steps in and the failure is kept."""
    if not _anything_failed(packet, groups):
        return ReasoningResult((), ReasoningTrace(reasoner=NOT_NEEDED, model=None, request="", response="")), None
    try:
        return reasoning.propose_attribution(packet), None
    except ReasoningUnavailable as problem:
        return RuleReasoner().propose_attribution(packet), str(problem)


def _anything_failed(packet: EvidencePacket, groups: Sequence[SignalGroup]) -> bool:
    return bool(
        groups
        or packet.traffic.failed_requests
        or any(is_error_level(line) for line in packet.logs)
        or any(span.failed for span in packet.spans)
    )


def _unavailable(failure: str) -> Check:
    return Check(
        "The reasoning step answered",
        False,
        f"the reasoning step was unavailable ({failure}), so only the rules read the evidence",
    )


def _checked_finding(
    proposal: Proposal,
    case: _Case,
    packet: EvidencePacket,
    records: Records,
    groups: Sequence[SignalGroup],
    answered: Sequence[Check],
) -> Finding:
    reading = read_proposal(proposal, packet, records, groups)
    if reading.group is None:
        return _unreadable_finding(proposal, reading.checks, case)
    finding = _finding(reading.group, case)
    named_cause = cause_checks(proposal, finding.cause, case.changes)
    checks = [*reading.checks, *named_cause, *evidence_checks(finding.evidence, finding.ruled_out), *answered]
    refused = any(not check.passed for check in named_cause)
    return _settle(finding, reading.group, proposal, checks, cause_refused=refused)


def _settle(
    finding: Finding,
    group: SignalGroup,
    proposal: Proposal | None,
    checks: Sequence[Check],
    cause_refused: bool = False,
) -> Finding:
    """The verdict after the checks: attributed only when the proposal and the rules agree on everything."""
    details = "; ".join(check.detail for check in checks if not check.passed)
    verdict, reason = finding.verdict, finding.review_reason
    if finding.attributed and proposal and proposal.verdict != ATTRIBUTED:
        verdict = NEEDS_REVIEW
        reason = (
            f"The rule checks support {finding.cause.label}, but the proposal declined to name a cause. "
            "A reviewer has to decide."
        )
    elif finding.attributed and details:
        verdict, reason = NEEDS_REVIEW, f"A reviewer has to decide: {details}."
    elif cause_refused:
        reason = f"{reason} The proposal named {proposal.cause.change_event}, which the checks did not confirm."
    return replace(
        finding,
        verdict=verdict,
        review_reason=reason,
        summary=_summary(group, finding.cause if verdict == ATTRIBUTED else None, reason),
        proposal=proposal,
        checks=tuple(checks),
    )


def _unreported_findings(findings: Sequence[Finding], groups: Sequence[SignalGroup], case: _Case) -> list[Finding]:
    """Failures the rules read in the records that no proposal covers. They are kept and sent to review."""
    covered = {(finding.mode.id, finding.subset) for finding in findings if finding.mode}
    check = Check(
        "The reasoning step reported this failure",
        False,
        "the rules read this failure in the records, but the proposal does not mention it",
    )
    return [
        _settle(_finding(group, case), group, None, [check])
        for group in groups
        if (group.mode.id, group.subset) not in covered
    ]


def _unreadable_finding(proposal: Proposal, checks: Sequence[Check], case: _Case) -> Finding:
    """A proposal that names no known failure mode, or no stored record: nothing in it can be checked."""
    details = "; ".join(check.detail for check in checks if not check.passed)
    reason = f"A reviewer has to decide: {details}."
    return Finding(
        mode=None,
        caller=proposal.caller,
        upstream=proposal.upstream,
        subset=proposal.subset,
        pod=proposal.pod,
        canary_route=None,
        affected=Affected(UNSIZED, 0, 0),
        verdict=NEEDS_REVIEW,
        cause=None,
        candidates=(),
        evidence=(),
        ruled_out=(),
        unknowns=(),
        review_reason=reason,
        missing=(),
        summary=f"A proposed failure that the checks could not accept. No cause is attributed: {reason}",
        proposal=proposal,
        checks=tuple(checks),
    )


def _finding(group: SignalGroup, case: _Case) -> Finding:
    """What the rules can establish about one failure: its size, the change that fits, the evidence, the verdict."""
    population = _population(group, case)
    causes, off_path = _fitting_causes(group, population, case)
    cause = causes[0] if len(causes) == 1 else None
    evidence = _evidence(group, cause, population, case)
    alternatives = _ruled_out(group, cause, off_path, case)
    verdict, review_reason, missing = _decide(group, causes, evidence, alternatives, case)

    affected = Affected(population.name, len(population.failed), population.total)
    return Finding(
        mode=group.mode,
        caller=group.caller,
        upstream=group.upstream,
        subset=group.subset,
        pod=group.pod,
        canary_route=next((route for route in case.canary_routes if route.subset == group.subset), None),
        affected=affected,
        verdict=verdict,
        cause=cause,
        candidates=tuple(causes) if len(causes) > 1 else (),
        evidence=tuple(evidence),
        ruled_out=tuple(alternatives),
        unknowns=tuple(_unknowns(group, cause, evidence, case)),
        review_reason=review_reason,
        missing=tuple(missing),
        summary=_summary(group, cause if verdict == ATTRIBUTED else None, review_reason),
    )


def _population(group: SignalGroup, case: _Case) -> _Population:
    """Which requests the failure mode accounts for, using the same request fields as the indicator."""
    requests = case.requests
    if group.mode is RATE_LIMITED:
        name, members = MESH_SHED, [request for request in requests if request.mesh_rejected]
    elif group.subset:
        name, members = CANARY, [request for request in requests if request.is_canary]
    elif group.mode is RETRY_EXHAUSTED:
        name, members = RETRIES, [request for request in requests if request.attempt_number > 1]
    else:
        name, members = USER_VISIBLE, case.visible
    return _Population(name, [request for request in members if request.failed], len(members))


def _fitting_causes(
    group: SignalGroup, population: _Population, case: _Case
) -> tuple[list[Cause], list[tuple[Change, str]]]:
    """The live changes that can produce this failure mode, and those that could but sit on another service."""
    on_path = {group.caller, group.upstream} - {None}
    fitting, off_path = fitting_changes(group.mode, group.subset, on_path, case.live, case.logs, case.services)
    causes = []
    for change, fields in fitting:
        confirmed = target_service(change.object_name, case.services) is not None or bool(_logs_about(change, case.logs))
        causes.append(Cause(change, fields, _onset(change, population, case), target_confirmed=confirmed))
    return causes, off_path


def _onset(change: Change, population: _Population, case: _Case) -> Onset:
    effective_at = change.effective_at
    if effective_at <= case.data_start:
        return Onset(effective_at, in_data=False)
    before = [request for request in case.requests if request.timestamp < effective_at]
    return Onset(
        effective_at,
        in_data=True,
        failed_before=sum(1 for request in population.failed if request.timestamp < effective_at),
        requests_before=len(before),
        failed_after=sum(1 for request in population.failed if request.timestamp >= effective_at),
        requests_after=len(case.requests) - len(before),
    )


def _evidence(group: SignalGroup, cause: Cause | None, population: _Population, case: _Case) -> list[Evidence]:
    failed = len(population.failed)
    evidence = [
        Evidence(
            signal.kind,
            signal.record_id,
            signal.shows,
            distinguishing=signal.distinguishing,
            matches_failed_count=signal.counted is not None and signal.counted == failed,
            cited_as=signal.cited_as,
        )
        for signal in group.signals
    ]
    evidence += _context_counters(group, case)
    evidence += _subset_counters(group, failed, case)
    if cause:
        evidence += _logs_naming_the_change(cause, case)
    if not any(item.kind == METRIC for item in evidence):
        evidence += _impact_counters(failed, case)
    return list({item.record_id: item for item in evidence}.values())  # one entry per record


def _context_counters(group: SignalGroup, case: _Case) -> list[Evidence]:
    """Counters that are no signal alone but belong beside the mode's evidence, such as the total attempts."""
    evidence = []
    for series in case.metrics:
        found = counter_for(series.name)
        if found and found[0] is group.mode and found[1].fires == CONTEXT_ONLY:
            evidence.append(Evidence(METRIC, series.id, f"{series.name} = {series.value:,g}: {found[1].shows}"))
    return evidence


def _subset_counters(group: SignalGroup, failed: int, case: _Case) -> list[Evidence]:
    """Error counters labelled with the failing subset, for example rollout="canary"."""
    if not group.subset:
        return []
    return [
        Evidence(
            METRIC,
            series.id,
            f"{series.name} = {series.value:,g}: the errors counted on the {group.subset} subset",
            matches_failed_count=series.value == failed,
        )
        for series in case.metrics
        if "error" in series.name and group.subset in series.labels.values()
    ]


def _impact_counters(failed: int, case: _Case) -> list[Evidence]:
    """The edge's own error counter: it shows the impact, not the failure mode."""
    return [
        Evidence(
            METRIC,
            series.id,
            f"{series.name} = {series.value:,g}: the failed requests counted for {case.service}; it shows the impact, not the mode",
            matches_failed_count=series.value == failed,
        )
        for series in case.metrics
        if "error" in series.name and series.labels.get("service") == case.service
    ]


def _logs_naming_the_change(cause: Cause, case: _Case) -> list[Evidence]:
    named = [
        Evidence(LOG, line.id, f'{line.service} logged "{line.text}": it names {field.leaf} = {field.current_value}')
        for field, line in fields_named_in_logs(cause.change, case.logs)
    ]
    about = [
        Evidence(LOG, line.id, f'{line.service} logged "{line.text}" about {cause.change.object_ref}')
        for line in _logs_about(cause.change, case.logs)
    ]
    return named + about


def _logs_about(change: Change, logs: Sequence[LogLine]) -> list[LogLine]:
    """Log lines that name the changed object, for example resource "DestinationRule/ledger-service"."""
    return [line for line in logs if change.object_ref in line.message]


def _ruled_out(
    group: SignalGroup, cause: Cause | None, off_path: Sequence[tuple[Change, str]], case: _Case
) -> list[RuledOut]:
    observation = case.observation
    indicator, traffic = observation.indicator, observation.excluded_traffic
    alternatives = [
        *ruled_out.upstream_health(group, case.metrics, case.logs, case.spans),
        *ruled_out.call_reached_upstream(group),
        *ruled_out.whole_service_failing(group, case.service, indicator, traffic, case.metrics, case.logs, case.spans),
        *ruled_out.application_failing(group, indicator, case.spans),
        *ruled_out.more_users_failing(group, traffic),
        *ruled_out.changes_off_the_call_path(off_path, group),
    ]
    if cause:
        alternatives += ruled_out.earlier_changes(cause, replaced_changes(case.changes, cause.change), group.mode)
    return alternatives


def _decide(
    group: SignalGroup,
    causes: Sequence[Cause],
    evidence: Sequence[Evidence],
    alternatives: Sequence[RuledOut],
    case: _Case,
) -> tuple[str, str | None, list[str]]:
    """Attributed, or needs review with the reason and the evidence that is missing."""
    kinds = {METRIC: "metric series", LOG: "log line", SPAN: "trace span"}
    absent = [words for kind, words in kinds.items() if not any(item.kind == kind for item in evidence)]
    missing = [f"a {words} that shows this failure" for words in absent]

    if not causes:
        reason = (
            "No change in the stored history can produce this failure mode."
            if case.changes
            else "The stored history holds no change at all, so no object, field and value can be named."
        )
        return NEEDS_REVIEW, reason, missing + list(group.mode.cause_needs)
    if len(causes) > 1:
        return NEEDS_REVIEW, f"{len(causes)} changes can each produce this failure mode. A reviewer has to choose.", missing
    if absent:
        reason = f"The failure is correlated with {causes[0].label}, but no {' or '.join(absent)} supports the claim."
        return NEEDS_REVIEW, reason, missing
    if not alternatives:
        reason = f"The failure is correlated with {causes[0].label}, but no other explanation could be ruled out."
        return NEEDS_REVIEW, reason, ["evidence about the health of the services on the call path"]
    return ATTRIBUTED, None, []


def _unknowns(group: SignalGroup, cause: Cause | None, evidence: Sequence[Evidence], case: _Case) -> list[str]:
    """What the evidence leaves open, said plainly."""
    unknowns = []
    if not any(item.kind == METRIC and item.distinguishing for item in evidence):
        wanted = [counter.suffix for counter in group.mode.counters if counter.distinguishing]
        if wanted:
            unknowns.append(
                f"No {wanted[0]} counter is stored for this window, so the failure mode rests on the response "
                "flag in the log or trace, not on the distinguishing metric."
            )
    if not cause:
        return unknowns

    change, onset = cause.change, cause.onset
    if not cause.target_confirmed:
        where = group.upstream or group.caller
        unknowns.append(
            f"The change record does not say which service {change.object_ref} applies to. Its link to {where} "
            "rests on the failure mode and the field, not on a label."
        )
    if not onset.in_data:
        minutes = (case.data_start - onset.effective_at).total_seconds() / 60
        unknowns.append(
            f"The change took effect {_duration(minutes)} before the stored data starts, "
            "so the moment the failures began is not in the data."
        )
    elif onset.failed_before:
        rate = onset.failed_before / onset.requests_before if onset.requests_before else 0.0
        unknowns.append(
            f"{onset.failed_before:,} requests ({rate * 100:.1f}%) had already failed before this change took effect. "
            "This cause does not explain them."
        )
    if group.mode is RETRY_EXHAUSTED:
        unknowns.append("The retry policy multiplies the failed attempts. It does not explain why the first attempt failed.")
    if change.author:
        declared = "is recorded as a declared emergency" if change.is_emergency else "is not recorded as an emergency"
        unknowns.append(
            f'The rules do not judge whether the change was a mistake or a deliberate mitigation. '
            f'The commit message says "{change.message}" and the change {declared}.'
        )
    return unknowns


def _with_unexplained_failures(findings: list[Finding], case: _Case) -> list[Finding]:
    """Add the failures no finding explains. A proposal that also could not name their mode is shown with them."""
    unexplained = _unexplained_failures(findings, case)
    unsized = [finding for finding in findings if finding.affected.population == UNSIZED]
    if not unexplained or len(unsized) != 1:
        return findings + unexplained
    account = unsized[0]
    merged = replace(unexplained[0], proposal=account.proposal, checks=account.checks)
    return [finding for finding in findings if finding is not account] + [merged]


def _unexplained_failures(findings: Sequence[Finding], case: _Case) -> list[Finding]:
    """The SLO is burning, yet no evidence shows how the user-visible requests failed: say so, do not guess."""
    observation = case.observation
    explained = any(finding.affected.population == USER_VISIBLE for finding in findings)
    if not observation.burning or explained:
        return []
    indicator = observation.indicator
    used = {item.record_id for finding in findings for item in finding.evidence}
    evidence = [item for item in _impact_counters(indicator.user_visible_errors, case) if item.record_id not in used]
    reason = "No log line or trace span in the stored evidence shows how these requests failed."
    return [
        Finding(
            mode=None,
            caller=case.service,
            upstream=None,
            subset=None,
            pod=None,
            canary_route=None,
            affected=Affected(USER_VISIBLE, indicator.user_visible_errors, indicator.user_visible_total),
            verdict=NEEDS_REVIEW,
            cause=None,
            candidates=(),
            evidence=tuple(evidence),
            ruled_out=(),
            unknowns=(),
            review_reason=reason,
            missing=("a log line for one of the failing requests", "a trace span for one of the failing requests"),
            summary=f"Unexplained failures at {case.service}. No cause is attributed: {reason}",
        )
    ]


def _summary(group: SignalGroup, cause: Cause | None, review_reason: str | None) -> str:
    where = _where(group)
    if not cause:
        return f"{group.mode.title}: {where}. No cause is attributed: {review_reason}"
    first, *others = cause.fields
    change = cause.change
    text = (
        f"{group.mode.title}: {where}. Cause: {change.object_ref}, {first.field} changed "
        f"from {first.previous_value} to {first.current_value} by {cause.label}."
    )
    for field in others:
        text += f" The same change also set {field.field} from {field.previous_value} to {field.current_value}."
    return text


def _where(group: SignalGroup) -> str:
    if group.pod:
        return f"pod {group.pod} of {group.caller}"
    place = f"{group.caller} calling {group.upstream}" if group.upstream else f"at {group.caller}"
    return f"{place}, {group.subset} subset" if group.subset else place


def _duration(minutes: float) -> str:
    if minutes < 90:
        return f"{minutes:.0f} minutes"
    hours = minutes / 60
    return f"{hours:.1f} hours" if hours < 48 else f"{hours / 24:.1f} days"
