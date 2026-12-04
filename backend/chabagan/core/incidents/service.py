"""The incident commands (the IncidentCommand port): what the API and the page can ask the platform to do.

Every command follows the statement's order of checks (Section 12): the
fields, then the identifiers, then the permission, then the incident's
status. A refusal raises CommandRefused and leaves the incident unchanged.
A command that succeeds appends events to the history and tells the
listeners (Observer); it never edits a stored record.
"""
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable, Sequence

from chabagan.core.attribution.attribute import AttributionReport, attribute
from chabagan.core.attribution.changes import build_changes
from chabagan.core.attribution.finding import ATTRIBUTED, Finding
from chabagan.core.impact.assess import Impact, assess_impact
from chabagan.core.incidents import cause_review as review_rules
from chabagan.core.incidents.cause_review import ALLOWED_IN, ATTRIBUTE, DECLINE, RETRY, CauseReview
from chabagan.core.incidents.detection import detect
from chabagan.core.incidents.draft import Draft
from chabagan.core.incidents.errors import NotFound
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.incident import Incident, rebuild
from chabagan.core.incidents.lifecycle import OPEN_STATUSES, check_status
from chabagan.core.incidents.records import finding_record, indicator_record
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
from chabagan.core.ports import AuditStore, ChangeEvent, Clock, LogQuery, MetricsQuery, Notification, Reasoning, TraceQuery
from chabagan.core.roles import CHANGE_SEVERITY, REPLAY, Account, Roles
from chabagan.core.slo_config import SloConfig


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


class IncidentService:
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
            self._attribute_again(draft, incident, roles.platform)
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

    # ---- Shared machinery for the command modules ----

    def draft_for(self, incident: Incident) -> Draft:
        return Draft(incident.id, incident.status, self.clock.now(), len(incident.events))

    def commit(self, draft: Draft) -> None:
        """Write the events, then tell the listeners. Nothing is told if the write is refused."""
        written = self.audit.append(draft.events, draft.existing_events)
        for listener in self.listeners:
            listener.on_events(written)

    def _decide(self, dataset: Dataset, observation, attribution, platform: Account) -> ReplayDecision:
        service = observation.slo.service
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
        open_incident(draft, dataset, observation, attribution, detection, platform, recurrence_of, impact)
        self.commit(draft)
        return ReplayDecision(service, True, draft.incident_id, detection.reason, detection.notify, recurrence_of=recurrence_of)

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
        report = observe(dataset, config, self.telemetry.metrics)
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

    def _attribute_again(self, draft: Draft, incident: Incident, platform: Account) -> None:
        report, attribution = self._analyse(self._dataset(incident.dataset_id))
        observation = next(item for item in report.services if item.slo.service == incident.service)
        found = next((item for item in attribution.services if item.service == incident.service), None)
        if found is None:
            raise NotFound("telemetry for service", incident.service, "The dataset holds no requests for this service.")
        record_attribution(draft, found, detect(observation, found.findings), platform)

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
