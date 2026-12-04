"""Remediate and Verify: run an approved action once, measure the recovery, close only after it (R5, R6).

Every command follows the statement's order of checks (Section 12): the
fields, the identifiers, the idempotency key, the permission and approval,
then the incident's status. Refusals of an action are recorded in the history
before they are returned.
"""
from dataclasses import dataclass
from typing import Callable

from chabagan.core.incidents.draft import Draft
from chabagan.core.agent.autonomy import L2, L3
from chabagan.core.incidents.errors import AutonomyTooLow, CommandRefused, ConcurrentChange, InvalidInput, NotFound, VerificationRequired
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.lifecycle import Status, check_status
from chabagan.core.incidents.planning_events import APPROVED, record_human_escalation
from chabagan.core.incidents.service import IncidentService
from chabagan.core.observe import observe
from chabagan.core.planning.ladder import ESCALATE
from chabagan.core.ports import Aftermath, Outbox, Remediation
from chabagan.core.remediation import events
from chabagan.core.remediation.commands import ActionCommand
from chabagan.core.remediation.outbox import DONE, OutboxEntry
from chabagan.core.remediation.recovery import budget_used, healed_population, measure
from chabagan.core.roles import APPROVE_ACTION, CLOSE, EXECUTE_ACTION, REOPEN, VERIFY, Account

RUNNABLE_STATUSES = {Status.PLANNING, Status.AWAITING_APPROVAL}
WRITE_ATTEMPTS = 3  # a write that lost a race with another writer is rebuilt on fresh history this many times


@dataclass(frozen=True)
class ActionRequest:
    """The body of POST /incidents/{id}/actions (the Section 12 worked request)."""

    actor: str
    plan_id: str
    action_id: str
    idempotency_key: str
    action: str | None = None  # the ladder step, checked against the plan when given
    target: str | None = None  # the object, checked against the plan when given


@dataclass(frozen=True)
class ActionAnswer:
    incident: Incident
    idempotency_key: str
    replayed: bool  # True: this key was seen before; nothing was applied again
    outcome: dict | None  # the first outcome, once the worker has run it


class RemediationService:
    def __init__(
        self,
        incidents: IncidentService,
        cluster: Remediation,
        aftermath: Aftermath,
        outbox: Outbox,
        stale_after_seconds: float = 60,
    ):
        self.incidents = incidents
        self.cluster = cluster
        self.aftermath = aftermath
        self.outbox = outbox
        self.stale_after_seconds = stale_after_seconds  # a claimed entry older than this is picked up again

    # ---- Step 12: run an action ----

    def request_action(self, incident_id: str, request: ActionRequest) -> ActionAnswer:
        _check_request_fields(request)
        incident = self.incidents.incident(incident_id)
        roles = self.incidents.settings.roles()
        account = roles.account(request.actor)
        action = _planned_action(incident, request)

        earlier = self.outbox.find(request.idempotency_key)
        if earlier is not None:
            return self._replay(incident, action, earlier, account)

        roles.require(account, EXECUTE_ACTION)
        try:
            level = self.incidents.autonomy_level(incident, action["step"])
            refusal = events.execution_refusal(incident, action, roles.holders(APPROVE_ACTION), level)
            if refusal is not None:
                raise refusal
            if account.is_machine:
                self._check_autonomy(incident, action)
            check_status(incident.status, RUNNABLE_STATUSES, "run an action")
        except CommandRefused as refused:
            self._write(incident.id, lambda draft, _incident: events.record_refusal(draft, action["id"], refused, account))
            raise

        entry = OutboxEntry(
            key=request.idempotency_key,
            incident_id=incident.id,
            action_id=action["id"],
            payload={
                "dataset_id": incident.dataset_id,
                "action": action,
                "requested_by": account.id,
                "evidence": _evidence(incident),
            },
            created_at=self.incidents.clock.now(),
        )
        draft = self.incidents.draft_for(incident)
        if action["step"] == ESCALATE:
            # Handing over to a person changes nothing in the cluster: it is recorded at once.
            record_human_escalation(draft, f"ran the plan's last step ({action['title']})", account)
            entry = OutboxEntry(**{**entry.__dict__, "status": DONE, "result": {"outcome": "escalated"}})
        else:
            events.record_dispatch(draft, action, entry.key, account)
        self.incidents.commit(draft, [entry])  # the status change and the outbox entry, in one transaction
        return ActionAnswer(self.incidents.incident(incident.id), entry.key, replayed=False, outcome=entry.result)

    def preview(self, incident: Incident, action_id: str, actor: str) -> dict:
        """A dry run: would this action run for this caller now, and if not, why. Nothing is written."""
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        action = _planned_action(incident, ActionRequest(actor, incident.plan["id"] if incident.plan else "", action_id, "preview"))
        level = self.incidents.autonomy_level(incident, action["step"])
        try:
            refusal = events.execution_refusal(incident, action, roles.holders(APPROVE_ACTION), level)
            if refusal is not None:
                raise refusal
            if account.is_machine:
                self._check_autonomy(incident, action)
            check_status(incident.status, RUNNABLE_STATUSES, "run an action")
        except CommandRefused as refused:
            return {"dry_run": True, "would_run": False, "autonomy": level, "why": refused.message}
        changes = [f"{edit['field']}: {edit['current_value']} -> {edit['new_value']}" for edit in action.get("edits") or []]
        return {"dry_run": True, "would_run": True, "autonomy": level, "would_change": changes, "target": action.get("target")}

    def run_pending(self, limit: int = 20) -> int:
        """The worker: apply waiting actions one by one. Returns how many it handled."""
        handled = 0
        while handled < limit and self.run_next():
            handled += 1
        return handled

    def run_next(self) -> bool:
        now = self.incidents.clock.now()
        self.outbox.heartbeat(now)
        entry = self.outbox.claim_next(now, self.stale_after_seconds)
        if entry is None:
            return False
        with self.incidents.stages.stage("execute"):
            return self._run_entry(entry)

    def _run_entry(self, entry: OutboxEntry) -> bool:
        incident = self.incidents.incident(entry.incident_id)
        recorded = next((item for item in incident.executions if item["idempotency_key"] == entry.key), None)
        if recorded is not None:
            # A worker stopped after recording but before finishing the entry: finish it, apply nothing.
            self.outbox.finish(entry.key, {key: recorded[key] for key in ("outcome", "before", "after", "detail")})
            return True

        result = ActionCommand(entry.key, entry.payload["dataset_id"], entry.payload["action"]).run(self.cluster)
        platform = self.incidents.settings.roles().platform
        self._write(entry.incident_id, lambda draft, fresh: events.record_executed(draft, fresh, entry, result, platform))
        self.outbox.finish(entry.key, result.record())
        if not result.failed:
            self.verify(entry.incident_id, platform.id)
        return True

    # ---- Step 13: verify, close, reopen ----

    def verify(self, incident_id: str, actor: str) -> Incident:
        """Measure the window after the action with the same R1 calculation. Only that decides recovery."""
        incident = self.incidents.incident(incident_id)
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        roles.require(account, VERIFY)
        check_status(incident.status, {Status.VERIFYING}, "verify the recovery")

        safety = self.incidents.settings.safety()
        healed, removed = healed_population(incident, self.cluster)
        number = len(incident.verifications) + 1
        dataset_id = self.aftermath.next_window(incident.dataset_id, f"{incident.id}-{number}", healed)
        dataset = self.incidents.telemetry.metrics.get_dataset(dataset_id)
        report = observe(dataset, self.incidents.settings.slo(), self.incidents.telemetry.metrics)
        observation = next(item for item in report.services if item.slo.service == incident.service)
        verification = measure(number, dataset_id, observation, healed, removed, safety.recovered_below_burn_rate)

        def build(draft: Draft, fresh: Incident) -> None:
            if verification.recovered:
                events.record_recovered(draft, verification, account)
                return
            failed = 1 + sum(1 for item in fresh.verifications if not item["recovered"])
            escalate = verification.cause_removed or failed >= safety.max_failed_verifications
            events.record_not_recovered(draft, fresh, verification, escalate, account)

        self._write(incident.id, build)
        return self.incidents.incident(incident.id)

    def close(self, incident_id: str, actor: str, reason: str | None) -> Incident:
        """A person closes, and only after a recorded verification. A refused closure is recorded too."""
        incident = self.incidents.incident(incident_id)
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        roles.require(account, CLOSE)
        if incident.status is Status.RESOLVED:
            check_status(incident.status, {Status.VERIFYING}, "close")
        if not (incident.status is Status.VERIFYING and incident.recovery_verified):
            refusal = VerificationRequired(
                "A verification that the indicator recovered must be recorded before closing.",
                f"The incident stays {incident.status.value}. Run an approved action and let the platform measure the recovery.",
            )
            self._write(incident.id, lambda draft, fresh: events.record_closure_refused(draft, fresh, refusal.message, account))
            raise refusal

        def build(draft: Draft, fresh: Incident) -> None:
            events.record_closure(draft, fresh.verifications[-1], budget_used(fresh), reason, account)

        self._write(incident.id, build)
        return self.incidents.incident(incident.id)

    def reopen(self, incident_id: str, actor: str, reason: str | None) -> Incident:
        """The failure is back: the incident returns to attribution, and its first closure stays on record."""
        if not (reason and reason.strip()):
            raise InvalidInput("reason is required to reopen an incident.", "Say what came back.")
        incident = self.incidents.incident(incident_id)
        roles = self.incidents.settings.roles()
        account = roles.account(actor)
        roles.require(account, REOPEN)
        check_status(incident.status, {Status.RESOLVED}, "reopen")

        def build(draft: Draft, fresh: Incident) -> None:
            events.record_reopen(draft, reason, account)
            self.incidents.attribute_again(draft, fresh, roles.platform)

        self._write(incident.id, build)
        return self.incidents.incident(incident.id)

    # ---- Shared ----

    def _check_autonomy(self, incident: Incident, action: dict) -> None:
        """The platform acts on its own only up to the level a person or the configuration allows (L2 needs an approval)."""
        level = self.incidents.autonomy_level(incident, action["step"])
        approved = incident.action_states[action["id"]]["state"] == APPROVED
        if level == L3 or (level == L2 and approved):
            return
        needs = "a person's approval of this exact action" if level == L2 else "a person to run it"
        raise AutonomyTooLow(
            f"{action['step']} is at autonomy {level} on {incident.id}: the platform may not run it on its own.",
            f"It needs {needs}. A person can run it, or raise the level with a reason.",
        )

    def _replay(self, incident: Incident, action: dict, earlier: OutboxEntry, account: Account) -> ActionAnswer:
        """The same key again: record it, apply nothing, and return the first outcome, whatever the status is now."""
        if (earlier.incident_id, earlier.action_id) != (incident.id, action["id"]):
            raise InvalidInput(
                "idempotency_key was already used for another action.",
                f"Key {earlier.key} belongs to {earlier.action_id} of {earlier.incident_id}. Use a new key.",
            )
        self._write(incident.id, lambda draft, _fresh: events.record_replay(draft, earlier, account))
        return ActionAnswer(self.incidents.incident(incident.id), earlier.key, replayed=True, outcome=earlier.result)

    def _write(self, incident_id: str, build: Callable[[Draft, Incident], None]) -> None:
        """Build the events on the latest history and write them; rebuild if another writer came first."""
        for attempt in range(WRITE_ATTEMPTS):
            incident = self.incidents.incident(incident_id)
            draft = self.incidents.draft_for(incident)
            build(draft, incident)
            try:
                self.incidents.commit(draft)
                return
            except ConcurrentChange:
                if attempt == WRITE_ATTEMPTS - 1:
                    raise


def _check_request_fields(request: ActionRequest) -> None:
    missing = [name for name in ("actor", "plan_id", "action_id", "idempotency_key") if not (getattr(request, name) or "").strip()]
    if missing:
        raise InvalidInput(f"Missing: {', '.join(missing)}.", "Name the plan, the action, who asks, and a new idempotency key.")


def _planned_action(incident: Incident, request: ActionRequest) -> dict:
    """The action must be in the incident's current plan; a stated step or target must match it."""
    plan = incident.plan
    if plan is None or plan["id"] != request.plan_id:
        current = plan["id"] if plan else "none"
        raise NotFound("plan", request.plan_id, f"The incident's current plan is {current}.")
    action = next((item for item in plan["actions"] if item["id"] == request.action_id), None)
    if action is None:
        raise NotFound("action", request.action_id, f"Use an action of plan {plan['id']}.")
    if request.action and request.action != action["step"]:
        raise InvalidInput("action does not match the plan.", f"{action['id']} is a {action['step']}, not a {request.action}.")
    if request.target and request.target != action.get("target"):
        raise NotFound("target", request.target, f"{action['id']} changes {action.get('target') or 'no object'}.")
    return action


def _evidence(incident: Incident) -> list[str]:
    """What justified the action: the cause's change and the records the finding rests on."""
    lead = incident.lead_finding or {}
    from_finding = [item["record_id"] for item in lead.get("evidence", [])]
    from_cause = [incident.cause["change_event"]] if incident.cause else []
    return list(dict.fromkeys([*from_cause, *from_finding]))
