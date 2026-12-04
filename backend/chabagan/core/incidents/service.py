"""The incident commands (the IncidentCommand port): what the API and the page can ask the platform to do.

Every command follows the statement's order of checks (Section 12): the
fields, then the identifiers, then the permission, then the incident's
status. A refusal raises CommandRefused and leaves the incident unchanged.
A command that succeeds appends events to the history and tells the
listeners (Observer); it never edits a stored record.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from chabagan.core.agent.autonomy import level_for
from chabagan.core.agent.settings import LEVELS, AgentSettings
from typing import Callable, Sequence

from chabagan.core.attribution.attribute import AttributionReport, attribute
from chabagan.core.attribution.changes import build_changes
from chabagan.core.attribution.finding import ATTRIBUTED, Finding
from chabagan.core.counter_attribution.analyse import CounterAnalysis
from chabagan.core.counter_attribution.analyse import Telemetry as CounterTelemetry
from chabagan.core.counter_attribution.analyse import analyse as analyse_counters
from chabagan.core.counter_attribution.incident import blast_radius as counter_blast
from chabagan.core.counter_attribution.incident import detect as detect_counters
from chabagan.core.counter_attribution.incident import finding_record as counter_finding
from chabagan.core.counter_attribution.incident import indicator_record as counter_indicator
from chabagan.core.counter_slo.observe import observe_counters
from chabagan.core.impact.assess import Impact, assess_impact
from chabagan.core.impact.severity import decide_severity
from chabagan.core.impact.blast_radius import SERVICE
from chabagan.core.incidents import cause_review as review_rules
from chabagan.core.incidents import history as h
from chabagan.core.incidents.cause_review import ALLOWED_IN, ATTRIBUTE, DECLINE, RETRY, CauseReview
from chabagan.core.git_remediation.sync_windows import parse_windows
from chabagan.core.learning.corrections import corrections_from
from chabagan.core.incidents.counter_replay import open_counter_incident
from chabagan.core.incidents.two_part_events import record_two_part
from chabagan.core.counter_slo.series import counts_for
from chabagan.core.verification.removal import find_removal
from chabagan.core.verification.symptom import check_symptom
from chabagan.core.verification.two_part import TwoPartCheck, combine
from chabagan.core.incidents.detection import detect
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.errors import CauseNotConfirmed, InvalidInput, NotFound
from chabagan.core.incidents.plan_edit import check_edit_fields, edited_plan
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.incident import CONFIRMED, CORRECTED, Incident, rebuild
from chabagan.core.incidents.lifecycle import ALLOWED_MOVES, OPEN_STATUSES, Status, check_status
from chabagan.core.incidents.planning_events import (
    APPROVE,
    ESCALATE_DECISION,
    REJECT,
    check_decision_fields,
    check_pending,
    find_action,
    record_approval,
    record_human_escalation,
    record_plan,
    record_rejection,
    record_resume,
)
from chabagan.core.incidents.records import finding_record, indicator_record, reasoning_record
from chabagan.core.incidents.replay import ReplayDecision, open_incident, record_attribution, record_replay_again
from chabagan.core.incidents.severity_events import (
    check_severity_change,
    has_cause,
    reassess_after_cause,
    record_human_severity,
)
from chabagan.core.indicator import user_visible
from chabagan.core.model import Dataset
from chabagan.core.observe import ObserveReport, ServiceObservation, observe
from chabagan.core.planning.guards import GateContext, GateDecision, run_gate
from chabagan.core.planning.ladder import LADDER, Plan
from chabagan.core.planning.plan_builder import PlanInput, build_plan
from chabagan.core.planning.safety_config import SafetyConfig
from chabagan.core.remediation.outbox import OutboxEntry
from chabagan.core.ports import AuditStore, ChangeEvent, Clock, LogQuery, MetricsQuery, Notification, Reasoning, TraceQuery
from chabagan.core.roles import (
    APPROVE_ACTION,
    CHANGE_SEVERITY,
    EDIT_PLAN,
    ESCALATE,
    PROPOSE_PLAN,
    REJECT_ACTION,
    REPLAY,
    RESUME,
    SET_AUTONOMY,
    VERIFY,
    Account,
    Roles,
)
from chabagan.core.slo_config import SloConfig
from chabagan.core.stage_tracing import NO_STAGE_TRACING, StageTracer


DECISION_PERMISSIONS = {APPROVE: APPROVE_ACTION, REJECT: REJECT_ACTION, ESCALATE_DECISION: ESCALATE}
DECISION_EVENTS = {h.ACTION_APPROVED, h.ACTION_REFUSED, h.INCIDENT_ESCALATED}  # a person or the platform answered
AGENT_NOTES = {h.AGENT_STARTED, h.AGENT_STOPPED, h.INJECTION_FLAGGED}
LEVELS_BY_STEP = tuple(step for step, _title in LADDER)
# The statuses an incident may be escalated from.
ESCALATABLE = {status for status, moves in ALLOWED_MOVES.items() if Status.ESCALATED in moves}


@dataclass(frozen=True)
class Telemetry:
    """The read ports the stages use."""

    metrics: MetricsQuery
    logs: LogQuery
    traces: TraceQuery
    changes: ChangeEvent


@dataclass(frozen=True)
class Settings:
    """Read on every command, so an edited configuration file takes effect at once."""

    slo: Callable[[], SloConfig]
    roles: Callable[[], Roles]
    reasoning: Callable[[], Reasoning]
    safety: Callable[[], SafetyConfig]
    agent: Callable[[], AgentSettings] = AgentSettings  # autonomy levels and limits from config/agent.yaml
    kill_switch: Callable[[], bool] = lambda: False  # the switch a person presses on the page


class IncidentService:
    stages: StageTracer = NO_STAGE_TRACING  # marks each pipeline stage for the platform's own traces (R13)

    def __init__(
        self,
        telemetry: Telemetry,
        audit: AuditStore,
        clock: Clock,
        listeners: Sequence[Notification],
        settings: Settings,
    ):
        self.telemetry = telemetry
        self.audit = audit
        self.clock = clock
        self.listeners = listeners
        self.settings = settings

    # ---- Queries ----

    def incident(self, incident_id: str) -> Incident:
        events = self.audit.incident_events(incident_id)
        if not events:
            raise NotFound("incident", incident_id, "List the incidents with GET /api/incidents.")
        return rebuild(events)

    def incidents(self, severity: str | None = None, status: str | None = None, service: str | None = None) -> list[Incident]:
        found = [rebuild(events) for events in _by_incident(self.audit.all_events())]
        return [
            incident
            for incident in found
            if (severity is None or incident.severity == severity)
            and (status is None or incident.status.value == status)
            and (service is None or incident.service == service)
        ]

    def history(self, entity_id: str) -> list[HistoryEvent]:
        events = self.audit.entity_events(entity_id)
        if not events:
            raise NotFound("incident, plan or action", entity_id, "Use an id shown on an incident page.")
        return events

    # ---- Commands ----

    def replay(self, dataset_id: str, actor: str) -> list[ReplayDecision]:
        """Run Observe and Attribute on stored telemetry and let the platform decide whether to open incidents."""
        roles = self.settings.roles()
        account = roles.account(actor)
        dataset = self._dataset(dataset_id)
        roles.require(account, REPLAY)

        if self._counters_only(dataset):
            return [self._replay_counters(dataset, roles.platform)]
        report, attribution = self._analyse(dataset)
        by_service = {item.service: item for item in attribution.services}
        return [
            self._decide(dataset, observation, by_service[observation.slo.service], roles.platform)
            for observation in report.services
            if observation.slo.service in by_service
        ]

    def review_cause(self, incident_id: str, review: CauseReview) -> Incident:
        """The operator confirms, corrects or declines the cause, or asks the platform to try again."""
        review_rules.check_fields(review)

        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(review.actor)
        named = None
        if review.decision == ATTRIBUTE:
            named = review_rules.find_named_cause(review, self._changes(incident.dataset_id))
            review_rules.check_evidence(review.evidence, self._record_ids(incident.dataset_id))

        roles.require(account, review_rules.permission_for(review, incident, named))
        check_status(incident.status, ALLOWED_IN[review.decision], f"{review.decision} the cause")
        if named is not None:
            review_rules.check_correction(review, incident, named)

        draft = self.draft_for(incident)
        if review.decision == ATTRIBUTE:
            review_rules.record_attribution(draft, incident, review, named, account)
        elif review.decision == DECLINE:
            review_rules.record_decline(draft, incident, review, account)
        elif review.decision == RETRY:
            review_rules.record_retry_request(draft, review, account)
            self.attribute_again(draft, incident, roles.platform)
        cause_state = rebuild([*incident.events, *draft.events]).cause_state
        reassess_after_cause(draft, incident, has_cause(cause_state), self.settings.slo().burn_rate_ladder, roles.platform)
        self.commit(draft)
        return self.incident(incident_id)

    def change_severity(self, incident_id: str, actor: str, severity: str | None, reason: str | None) -> Incident:
        """A human sets the severity with a reason (Section 11, PATCH /incidents/{id}). The platform keeps it."""
        check_severity_change(severity, reason)
        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(actor)
        roles.require(account, CHANGE_SEVERITY)
        check_status(incident.status, set(OPEN_STATUSES), "change the severity")

        draft = self.draft_for(incident)
        record_human_severity(draft, incident, severity, reason, account)
        self.commit(draft)
        return self.incident(incident_id)

    def propose_plan(self, incident_id: str, actor: str) -> Incident:
        """Build a fix plan from the ladder and put every action through the safety gate."""
        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(actor)
        roles.require(account, PROPOSE_PLAN)
        check_status(incident.status, {Status.ATTRIBUTED, Status.PLANNING}, "plan a fix")
        if incident.cause_state not in (CONFIRMED, CORRECTED):
            raise CauseNotConfirmed(
                "The cause is still a proposal; a fix is planned only for a cause a human confirmed.",
                "Confirm or correct the cause first (POST /api/incidents/{id}/attribution).",
            )

        plan, gate = self._plan(incident, roles)
        draft = self.draft_for(incident)
        record_plan(draft, incident, plan, gate, account, roles.platform)
        self.commit(draft)
        return self.incident(incident_id)

    def decide_action(self, incident_id: str, actor: str, decision: str, action_id: str | None, reason: str | None) -> Incident:
        """Approve or reject a held action, or escalate the incident to a human (Section 11, approvals)."""
        check_decision_fields(decision, action_id, reason)
        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(actor)
        action = find_action(incident, action_id) if decision != ESCALATE_DECISION else None
        roles.require(account, DECISION_PERMISSIONS[decision])
        if action is not None:
            check_status(incident.status, {Status.AWAITING_APPROVAL}, f"{decision} an action")
            check_pending(incident, action)
        else:
            check_status(incident.status, ESCALATABLE, "escalate")

        draft = self.draft_for(incident)
        if decision == APPROVE:
            record_approval(draft, action, reason, account)
        elif decision == REJECT:
            record_rejection(draft, action, reason, account)
        else:
            record_human_escalation(draft, reason, account)
        self.commit(draft)
        return self.incident(incident_id)

    def resume(self, incident_id: str, actor: str, reason: str | None) -> Incident:
        """A human takes ownership of an escalated incident; planning starts again, the escalation stays on record."""
        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(actor)
        roles.require(account, RESUME)
        check_status(incident.status, {Status.ESCALATED}, "resume")

        draft = self.draft_for(incident)
        record_resume(draft, incident, reason, account)
        self.commit(draft)
        return self.incident(incident_id)

    # ---- Human controls over the platform's own actions (R15) ----

    def set_autonomy(self, incident_id: str, actor: str, step: str, level: str, reason: str | None) -> Incident:
        """A person changes how far the platform may act on one ladder step of this incident. The model never can."""
        if step not in LEVELS_BY_STEP or level not in LEVELS:
            raise InvalidInput(
                "step must be a ladder step and level one of L0, L1, L2, L3.",
                f"Steps: {', '.join(LEVELS_BY_STEP)}.",
            )
        if not (reason and reason.strip()):
            raise InvalidInput("reason is required to change an autonomy level.", "Say why.")
        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(actor)
        roles.require(account, SET_AUTONOMY)
        check_status(incident.status, set(OPEN_STATUSES), "change the autonomy level")

        previous = self.autonomy_level(incident, step)
        draft = self.draft_for(incident)
        note = f"{account.id} set {step} from {previous} to {level}. Reason: {reason}"
        draft.add(h.AUTONOMY_CHANGED, account, note, data={"step": step, "level": level, "previous": previous, "reason": reason})
        self.commit(draft)
        return self.incident(incident_id)

    def edit_plan(self, incident_id: str, actor: str, plan_id: str, action_id: str, changes: dict, reason: str | None) -> Incident:
        """A person changes an action's values before it runs. The edit is a correction, and the new plan is checked again."""
        check_edit_fields(changes, reason)
        incident = self.incident(incident_id)
        roles = self.settings.roles()
        account = roles.account(actor)
        if incident.plan is None or incident.plan["id"] != plan_id:
            raise NotFound("plan", plan_id, f"The incident's current plan is {incident.plan['id'] if incident.plan else 'none'}.")
        number = 1 + sum(1 for event in incident.events if event.event_type == h.PLAN_PROPOSED)
        plan, correction = edited_plan(incident.plan, action_id, changes, f"{incident.id}-P{number}")
        roles.require(account, EDIT_PLAN)
        check_status(incident.status, {Status.PLANNING, Status.AWAITING_APPROVAL}, "edit the plan")

        context = self._gate_context(incident, roles, self._changes(incident.dataset_id))
        gate = {action.id: run_gate(action, context) for action in plan.actions}
        draft = self.draft_for(incident)
        record_plan(draft, incident, plan, gate, account, roles.platform, correction={**correction, "reason": reason})
        self.commit(draft)
        return self.incident(incident_id)

    def ask_operator(self, incident_id: str, question: str) -> Incident:
        """The agent is unsure: it asks a person one specific question instead of guessing."""
        incident = self.incident(incident_id)
        platform = self.settings.roles().platform
        draft = self.draft_for(incident)
        draft.add(h.OPERATOR_QUESTION, platform, f"The agent asks: {question}", data={"question": question})
        self.commit(draft)
        return self.incident(incident_id)

    def note_agent(self, incident_id: str, event_type: str, note: str, data: dict, account: Account | None = None) -> None:
        """An agent run's start, end or a flagged injection. A note only: it never moves the incident."""
        if event_type not in AGENT_NOTES:
            raise InvalidInput(f"{event_type} is not an agent note.", "Agent runs only add notes to the history.")
        incident = self.incident(incident_id)
        draft = self.draft_for(incident)
        draft.add(event_type, account or self.settings.roles().platform, note, data=data)
        self.commit(draft)

    def evidence_ids(self, dataset_id: str) -> set[str]:
        """Every record id a claim may cite: metric series, log lines, spans, change events and revisions."""
        revisions = {revision.id for revision in self.telemetry.changes.config_revisions(dataset_id)}
        return {*self._record_ids(dataset_id), *(change.id for change in self._changes(dataset_id)), *revisions}

    def escalate_for_platform(self, incident_id: str, reason: str, evidence: list[str]) -> bool:
        """Automatic handling stopped (for example a budget breach). Returns False when the status does not allow it."""
        incident = self.incident(incident_id)
        if incident.status not in ESCALATABLE:
            return False
        draft = self.draft_for(incident)
        draft.add(h.INCIDENT_ESCALATED, self.settings.roles().platform, f"Automatic handling stopped: {reason}",
                  move_to=Status.ESCALATED, data={"reason": reason, "evidence": evidence})
        self.commit(draft)
        return True

    def escalate_unanswered_approvals(self, now) -> list[str]:
        """An approval request older than the timeout escalates. It never approves itself."""
        timeout = timedelta(minutes=self.settings.agent().approval_timeout_minutes)
        escalated = []
        for incident in self.incidents(status=Status.AWAITING_APPROVAL.value):
            asked = max((event.at for event in incident.events if event.event_type == h.APPROVAL_REQUESTED), default=None)
            decided = max((event.at for event in incident.events if event.event_type in DECISION_EVENTS), default=None)
            if asked and (decided is None or decided < asked) and now - asked > timeout:
                minutes = int(timeout.total_seconds() // 60)
                if self.escalate_for_platform(incident.id, f"no one answered the approval request within {minutes} minutes; it is never approved automatically.", []):
                    escalated.append(incident.id)
        return escalated

    # ---- Shared machinery for the command modules ----

    def draft_for(self, incident: Incident) -> Draft:
        return Draft(incident.id, incident.status, self.clock.now(), len(incident.events))

    def commit(self, draft: Draft, outbox: Sequence[OutboxEntry] = ()) -> None:
        """Write the events (and any outbox entries, in the same transaction), then tell the listeners."""
        written = self.audit.append(draft.events, draft.existing_events, outbox)
        for listener in self.listeners:
            listener.on_events(written)

    def _decide(self, dataset: Dataset, observation, attribution, platform: Account) -> ReplayDecision:
        service = observation.slo.service
        with self.stages.stage("decide"):
            detection = detect(observation, attribution.findings)
        if not detection.opens:
            return ReplayDecision(service, False, None, detection.reason, None)

        latest = self._latest_incident(dataset.id, service)
        if latest is not None and latest.status in OPEN_STATUSES:
            draft = self.draft_for(latest)
            record_replay_again(draft, latest, observation, platform)
            self.commit(draft)
            return ReplayDecision(service, True, latest.id, detection.reason, detection.notify, already_open=True)

        recurrence_of = latest.id if latest is not None else None
        impact = self._impact(dataset, observation, detection.lead)
        draft = Draft(self.audit.new_incident_id(), None, self.clock.now(), 0)
        open_incident(draft, dataset, observation, attribution, detection, platform, recurrence_of, impact, self._corrections())
        self.commit(draft)
        return ReplayDecision(service, True, draft.incident_id, detection.reason, detection.notify, recurrence_of=recurrence_of)

    def check_cause_and_symptom(self, incident_id: str, actor: str) -> Incident:
        """R12: record, as two separate facts, whether the cause is gone and whether the symptom went with it."""
        incident = self.incident(incident_id)
        account = self.settings.roles().account(actor)
        self.settings.roles().require(account, VERIFY)
        check = self._two_part(incident.dataset_id, incident.cause, (incident.indicator or {}).get("measured_at"))
        if check is None:
            raise InvalidInput("This incident has no named cause on counter data to check.",
                               "The two-part check reads a Part II dataset and needs the incident's cause.")
        draft = self.draft_for(incident)
        record_two_part(draft, check, account)
        self.commit(draft)
        return self.incident(incident_id)

    def _two_part(self, dataset_id: str, cause: dict | None, sli_id: str | None) -> TwoPartCheck | None:
        """Cause removed (the change history) and symptom resolved (the R8 evaluator, with a hold period)."""
        config, safety = self.settings.slo(), self.settings.safety()
        sli = next((item for item in config.counter_slos.slis if item.id == sli_id), None)
        series = list(self.telemetry.metrics.counter_series(dataset_id))
        if cause is None or sli is None or not series:
            return None
        removal = find_removal(cause, self.telemetry.changes.change_records(dataset_id))
        since = removal.synced_at or datetime.fromisoformat(cause["committed_at"])
        counts = max(counts_for(sli, series), key=lambda item: sum(item.bad))
        start, step = series[0].start, series[0].step_seconds
        symptom = check_symptom(sli, counts, config.counter_slos, start, step, since,
                                safety.symptom_window, safety.symptom_hold, safety.recovered_below_burn_rate)
        return combine(removal, symptom, series, start, step)

    def _corrections(self):
        """What people corrected on earlier incidents; a new attribution checks it (R14)."""
        return corrections_from(self.incidents())

    # ---- Part II data: counters, no request rows ----

    def counter_analysis(self, dataset: Dataset, onset) -> CounterAnalysis:
        """The attribution over four change sources (R10). Reads only: nothing is written."""
        data = CounterTelemetry(
            counters=self.telemetry.metrics.counter_series(dataset.id),
            logs=self.telemetry.logs.log_lines(dataset.id),
            spans=self.telemetry.traces.trace_spans(dataset.id),
            changes=self.telemetry.changes.change_records(dataset.id),
            context=self.telemetry.metrics.dataset_context(dataset.id),
        )
        return analyse_counters(data, onset, dataset.window_end, self.settings.safety().emergency_pattern,
                                self.settings.agent().injection_patterns)

    def counter_analysis_for(self, dataset_id: str, onset=None) -> CounterAnalysis | None:
        """The analysis of a Part II dataset; the onset is the incident's, or the one its burning SLOs show."""
        dataset = self._dataset(dataset_id)
        if not self._counters_only(dataset):
            return None
        if onset is None:
            config = self.settings.slo()
            report = observe_counters(dataset, config, self.telemetry.metrics)
            onset = detect_counters(report.results, config.counter_slos, dataset.window_end).onset if report else None
        return self.counter_analysis(dataset, onset)

    def is_counter_dataset(self, dataset_id: str) -> bool:
        return self._counters_only(self._dataset(dataset_id))

    def _counters_only(self, dataset: Dataset) -> bool:
        return not self.telemetry.metrics.request_counts(dataset.id) and bool(self.telemetry.metrics.counter_series(dataset.id))

    def _replay_counters(self, dataset: Dataset, platform: Account) -> ReplayDecision:
        config = self.settings.slo()
        with self.stages.stage("observe"):
            report = observe_counters(dataset, config, self.telemetry.metrics)
        if report is None:
            return ReplayDecision("", False, None, "No counter SLO is configured (counter_slos in config/slo.yaml).", None)
        with self.stages.stage("decide"):
            detection = detect_counters(report.results, config.counter_slos, dataset.window_end)
        if not detection.opens:
            return ReplayDecision(detection.service, False, None, detection.reason, None)

        with self.stages.stage("attribute"):
            analysis = self.counter_analysis(dataset, detection.onset)
        indicator = counter_indicator(detection.lead, analysis, config.burn_rate_ladder)
        finding = counter_finding(analysis, detection.service)
        blast = counter_blast(analysis, indicator, detection.service)
        severity = decide_severity(indicator, blast, analysis.cause is not None and finding["cause"] is not None, config.burn_rate_ladder)
        impact = {**severity.record(), "blast_radius": blast,
                  "amplification": {"measured": False, "note": "Part II counters: retries are not split from first attempts here."}}
        records = {"indicator": indicator, "finding": finding, "impact": impact}

        latest = self._latest_incident(dataset.id, detection.service)
        if latest is not None and latest.status in OPEN_STATUSES:
            draft = self.draft_for(latest)
            draft.add(h.INDICATOR_COMPUTED, platform, f"Replayed again while {latest.id} is open; no duplicate incident.", data=indicator)
            self.commit(draft)
            return ReplayDecision(detection.service, True, latest.id, detection.reason, detection.notify, already_open=True)
        recurrence_of = latest.id if latest is not None else None
        draft = Draft(self.audit.new_incident_id(), None, self.clock.now(), 0)
        open_counter_incident(draft, dataset, detection, analysis, records, platform, recurrence_of, self._corrections())
        check = self._two_part(dataset.id, finding.get("cause"), detection.lead.sli_id)
        if check is not None and check.removal.by:  # the data already holds a change that undid the cause
            record_two_part(draft, check, platform)
        self.commit(draft)
        return ReplayDecision(detection.service, True, draft.incident_id, detection.reason, detection.notify, recurrence_of=recurrence_of)

    def _impact(self, dataset: Dataset, observation: ServiceObservation, lead: Finding | None) -> Impact:
        """Blast radius, retry amplification and severity, from the same records the incident stores."""
        config = self.settings.slo()
        slo = observation.slo
        start = dataset.window_end - timedelta(days=slo.window_days)
        requests = self.telemetry.metrics.request_observations(dataset.id, slo.service, start, dataset.window_end)
        return assess_impact(
            observation,
            indicator_record(observation),
            finding_record(lead) if lead else None,
            lead is not None and lead.verdict == ATTRIBUTED,
            user_visible(requests, config.exclusions),
            self.telemetry.traces.trace_spans(dataset.id),
            [entry.id for entry in self.telemetry.metrics.service_directory(dataset.id)],
            config,
        )

    def _analyse(self, dataset: Dataset) -> tuple[ObserveReport, AttributionReport]:
        """Observe and Attribute on the stored telemetry of one dataset."""
        config = self.settings.slo()
        with self.stages.stage("observe"):
            report = observe(dataset, config, self.telemetry.metrics)
        with self.stages.stage("attribute"):
            attribution = attribute(
                report,
                config,
                self.telemetry.metrics,
                self.telemetry.logs,
                self.telemetry.traces,
                self.telemetry.changes,
                self.settings.reasoning(),
            )
        return report, attribution

    def attribute_again(self, draft: Draft, incident: Incident, platform: Account) -> None:
        """Run Observe and Attribute again for an incident and record the platform's new reading."""
        report, attribution = self._analyse(self._dataset(incident.dataset_id))
        observation = next(item for item in report.services if item.slo.service == incident.service)
        found = next((item for item in attribution.services if item.service == incident.service), None)
        if found is None:
            raise NotFound("telemetry for service", incident.service, "The dataset holds no requests for this service.")
        record_attribution(draft, found, detect(observation, found.findings), platform)

    def _plan(self, incident: Incident, roles: Roles) -> tuple[Plan, dict[str, GateDecision]]:
        dataset_id = incident.dataset_id
        changes = self._changes(dataset_id)
        safety = self.settings.safety()
        number = 1 + sum(1 for event in incident.events if event.event_type == h.PLAN_PROPOSED)
        scope = (incident.blast_radius or {}).get("scope", SERVICE)
        plan = build_plan(
            PlanInput(
                plan_id=f"{incident.id}-P{number}",
                service=incident.service,
                cause=incident.cause,
                lead=incident.lead_finding,
                blast_radius=incident.blast_radius or {"routes": [], "scope": scope, "scope_name": incident.service},
                changes=changes,
                canary_routes=self.telemetry.changes.canary_routes(dataset_id),
                two_part=incident.two_part,
            ),
            safety,
        )
        context = self._gate_context(incident, roles, changes)
        with self.stages.stage("gate"):
            return plan, {action.id: run_gate(action, context) for action in plan.actions}

    def _gate_context(self, incident: Incident, roles: Roles, changes) -> GateContext:
        dataset_id = incident.dataset_id
        return GateContext(
            now=incident.telemetry_now(self.clock.now()),
            safety=self.settings.safety(),
            changes=changes,
            controllers=self.telemetry.changes.controllers(dataset_id),
            logs=self.telemetry.logs.log_lines(dataset_id),
            metrics=self.telemetry.metrics.metric_series(dataset_id),
            incident_scope=(incident.blast_radius or {}).get("scope", SERVICE),
            approvers=roles.holders(APPROVE_ACTION),
            autonomy=lambda step: self.autonomy_level(incident, step),
            sync_windows=parse_windows(self.telemetry.metrics.dataset_context(dataset_id).get("sync_windows") or []),
            gitops_events=self.telemetry.changes.change_records(dataset_id),
        )

    def autonomy_level(self, incident: Incident, step: str) -> str:
        """The level a ladder step has on this incident now: the kill switch, a person's change, then the config."""
        return level_for(step, self.settings.agent(), incident.autonomy_overrides, self.settings.kill_switch())

    def changes_of(self, dataset_id: str):
        """Every change event of a dataset: commits and earlier remediations."""
        return self._changes(dataset_id)

    def propose_attribution_for(self, incident: Incident) -> tuple[Finding | None, dict]:
        """Read the evidence again (the AI step) and return the lead finding. Nothing is written."""
        report, attribution = self._analyse(self._dataset(incident.dataset_id))
        observation = next(item for item in report.services if item.slo.service == incident.service)
        found = next((item for item in attribution.services if item.service == incident.service), None)
        if found is None:
            return None, {}
        return detect(observation, found.findings).lead, reasoning_record(found)

    def _changes(self, dataset_id: str):
        changes = self.telemetry.changes
        return build_changes(changes.config_revisions(dataset_id), changes.remediation_attempts(dataset_id))

    def _record_ids(self, dataset_id: str) -> set[str]:
        """Every metric series, log line and trace span id an operator may cite."""
        return {
            *(series.id for series in self.telemetry.metrics.metric_series(dataset_id)),
            *(line.id for line in self.telemetry.logs.log_lines(dataset_id)),
            *(span.id for span in self.telemetry.traces.trace_spans(dataset_id)),
        }

    def _latest_incident(self, dataset_id: str, service: str) -> Incident | None:
        same = [
            incident
            for incident in self.incidents(service=service)
            if incident.dataset_id == dataset_id
        ]
        return max(same, key=lambda incident: incident.opened_at, default=None)

    def _dataset(self, dataset_id: str) -> Dataset:
        found = self.telemetry.metrics.get_dataset(dataset_id)
        if found is None:
            raise NotFound("dataset", dataset_id, "Replay fixtures into the store with: python -m chabagan.ingest")
        return found


def _by_incident(events: Sequence[HistoryEvent]) -> list[list[HistoryEvent]]:
    grouped: dict[str, list[HistoryEvent]] = {}
    for event in events:
        grouped.setdefault(event.incident_id, []).append(event)
    return list(grouped.values())
