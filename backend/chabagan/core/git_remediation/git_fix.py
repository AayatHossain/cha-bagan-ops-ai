"""Remediate through Git as a Saga (statement R11):

    safety chain -> revert pull request -> a person's approval and CI -> merge -> sync confirmed -> verify

Every step that changes something has an undo; when a step fails the undos run
in reverse order. A Git fix is always at autonomy L1: the platform proposes and
opens the pull request, and only a named person approves it. Because the change
goes through Git, the GitOps controller applies it instead of fighting it.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Sequence

from chabagan.core.attribution.changes import build_changes
from chabagan.core.git_remediation import saga
from chabagan.core.git_remediation.ports import GitRepository, SagaStore
from chabagan.core.git_remediation.reconcile import predict_revert
from chabagan.core.git_remediation.revert_plan import PlanError, RevertPlan, plan_field_revert
from chabagan.core.git_remediation.sync_windows import SyncWindow, active_deny
from chabagan.core.incidents.errors import InvalidInput, NotFound, NotPermitted, TransitionNotAllowed
from chabagan.core.model import ChangeRecord, ConfigRevision, LogLine, MetricSeries, SyncController
from chabagan.core.planning.guards import DIRECT, GIT, REFUSED, GateContext, run_gate
from chabagan.core.planning.ladder import IDEMPOTENT, ROLL_BACK, Action, FieldEdit
from chabagan.core.planning.safety_config import SafetyConfig
from chabagan.core.roles import APPROVE_ACTION, PROPOSE_PLAN, Roles

GIT_AUTONOMY = "L1"  # every Git remediation: the platform proposes, a person approves


@dataclass(frozen=True)
class FixInputs:
    """What one dataset says about the change history and the controllers that apply it."""

    dataset_id: str
    now: datetime  # the replay's clock: the moment the data ends
    revisions: Sequence[ConfigRevision]
    changes: Sequence[ChangeRecord]
    controllers: Sequence[SyncController]
    windows: Sequence[SyncWindow]
    logs: Sequence[LogLine] = ()
    metrics: Sequence[MetricSeries] = ()


class GitFixService:
    def __init__(
        self,
        repository_for: Callable[[str], GitRepository],
        store: SagaStore,
        roles: Callable[[], Roles],
        safety: Callable[[], SafetyConfig],
    ):
        self.repository_for = repository_for
        self.store = store
        self.roles = roles
        self.safety = safety

    # ---- Read only ----

    def analyse(self, inputs: FixInputs, commit: str) -> dict:
        """The field-level plan, what a plain revert would break, and how each route would fare. Nothing is changed."""
        plan = self._plan(inputs, commit)
        repository = self.repository_for(inputs.dataset_id)
        repository.prepare(inputs.revisions)
        return {
            "plan": plan,
            "plain_revert_conflicts": repository.plain_revert_conflicts(commit),
            "sync": self._sync_expectation(inputs, plan, inputs.now),
            "direct_fix": [
                prediction for controller in self._owners(inputs, plan)
                if (prediction := predict_revert(controller, inputs.changes, inputs.now, inputs.windows)) is not None
            ],
            "gate": {route: run_gate(self._action(plan), self._context(inputs, route)).record() for route in (GIT, DIRECT)},
        }

    # ---- The Saga ----

    def get(self, saga_id: str, inputs: FixInputs) -> dict:
        return self._state(saga_id, inputs)

    def start(self, inputs: FixInputs, commit: str, actor: str) -> dict:
        roles = self.roles()
        account = roles.account(actor)
        roles.require(account, PROPOSE_PLAN)
        plan = self._plan(inputs, commit)
        self.repository_for(inputs.dataset_id).prepare(inputs.revisions)
        state = saga.new_state(self.store.new_id(), self._steps(inputs, plan), {"commit": commit, "started_by": account.id})
        return self._advance(inputs, plan, state, inputs.now)

    def approve(self, saga_id: str, inputs: FixInputs, actor: str, reason: str | None) -> dict:
        """A named person approves the pull request. The platform itself never can (autonomy L1)."""
        state = self._state(saga_id, inputs)
        roles = self.roles()
        account = roles.account(actor)
        if account.is_machine:
            raise NotPermitted(account.id, account.role, "approve a Git remediation", roles.holders(APPROVE_ACTION))
        roles.require(account, APPROVE_ACTION)
        if state["status"] != saga.WAITING or state["context"].get("approved_by"):
            raise TransitionNotAllowed(state["status"], None, "approve this Git fix")
        state["context"].update(approved_by=account.id, approval_reason=reason)
        return self._advance(inputs, self._plan(inputs, state["context"]["commit"]), state, inputs.now)

    def resume(self, saga_id: str, inputs: FixInputs, at: datetime | None = None) -> dict:
        """Run the steps again, for example once the sync is due. `at` lets a demo move the clock forward."""
        state = self._state(saga_id, inputs)
        return self._advance(inputs, self._plan(inputs, state["context"]["commit"]), state, at or inputs.now)

    def report_failure(self, saga_id: str, inputs: FixInputs, actor: str, reason: str | None) -> dict:
        """The fix did not hold (for example the indicator did not recover): undo every step, newest first."""
        if not (reason and reason.strip()):
            raise InvalidInput("reason is required to fail a Git fix.", "Say what failed.")
        state = self._state(saga_id, inputs)
        roles = self.roles()
        roles.require(roles.account(actor), APPROVE_ACTION)
        plan = self._plan(inputs, state["context"]["commit"])
        state = saga.fail(self._steps(inputs, plan), state, "verify", f"{actor}: {reason}", inputs.now)
        self.store.save(inputs.dataset_id, state)
        return state

    # ---- Steps ----

    def _steps(self, inputs: FixInputs, plan: RevertPlan) -> list[saga.SagaStep]:
        repository = self.repository_for(inputs.dataset_id)

        def safety_chain(_context: dict) -> saga.StepResult:
            decision = run_gate(self._action(plan), self._context(inputs, GIT))
            reasons = [f"{result.guard}: {result.reason}" for result in decision.stopping]
            if decision.outcome == REFUSED:
                return saga.StepResult(saga.FAILED, "Refused by the safety chain: " + " ".join(reasons))
            return saga.StepResult(saga.DONE, "The safety chain lets a Git fix go to review. " + " ".join(reasons),
                                   {"gate": decision.record()})

        def open_pull_request(_context: dict) -> saga.StepResult:
            title = f"Put back {', '.join(edit.field.rpartition('.')[2] for edit in plan.edits)} on {plan.target} (undo {plan.cause_commit})"
            pull_request = repository.open_pull_request(plan, title)
            return saga.StepResult(saga.DONE, f"Opened pull request #{pull_request['number']} on {pull_request['branch']}: {title}",
                                   {"pull_request": pull_request})

        def approval_and_ci(context: dict) -> saga.StepResult:
            checks = repository.run_checks(context["pull_request"], plan)
            failed = [check for check in checks if not check["passed"]]
            if failed:
                return saga.StepResult(saga.FAILED, "CI failed: " + "; ".join(f"{check['name']}: {check['detail']}" for check in failed))
            if not context.get("approved_by"):
                return saga.StepResult(saga.WAITING, f"CI passed ({len(checks)} checks). Waiting for a person's approval "
                                                     f"(autonomy {GIT_AUTONOMY}: every Git fix needs one).", {"checks": checks})
            return saga.StepResult(saga.DONE, f"Approved by {context['approved_by']}; CI passed.", {"checks": checks})

        def merge(context: dict) -> saga.StepResult:
            commit = repository.merge(context["pull_request"], context["approved_by"])
            return saga.StepResult(saga.DONE, f"Merged as {commit}.", {"merge_commit": commit})

        def sync_confirmed(context: dict) -> saga.StepResult:
            expected = self._sync_expectation(inputs, plan, context.get("_now") or inputs.now)
            if expected["waiting"]:
                return saga.StepResult(saga.WAITING, expected["why"], {"sync_due": expected["at"]})
            return saga.StepResult(saga.DONE, expected["why"], {"synced_at": expected["at"]})

        def verify(_context: dict) -> saga.StepResult:
            live = repository.values(plan.path)
            wrong = [edit.field for edit in plan.edits if live.get(edit.field) != edit.restore_value]
            lost = [kept.commit for kept in plan.kept if live.get(kept.field) != kept.value]
            if wrong or lost:
                return saga.StepResult(saga.FAILED, f"Not as planned: fields not restored {wrong}, later changes lost {lost}.")
            kept = ", ".join(f"{item.commit} ({item.field} = {item.value})" for item in plan.kept) or "none"
            return saga.StepResult(saga.DONE, f"Git and the cluster hold the restored values; later changes kept: {kept}.")

        return [
            saga.SagaStep("safety_chain", safety_chain),
            saga.SagaStep("open_pull_request", open_pull_request,
                          lambda context: _closed(repository, context)),
            saga.SagaStep("approval_and_ci", approval_and_ci,
                          lambda context: f"Approval by {context.get('approved_by')} withdrawn."),
            saga.SagaStep("merge", merge,
                          lambda context: f"Merge reverted by {repository.revert_merge(context['merge_commit'], 'the Git fix failed')}."),
            saga.SagaStep("sync_confirmed", sync_confirmed),
            saga.SagaStep("verify", verify),
        ]

    # ---- Helpers ----

    def _advance(self, inputs: FixInputs, plan: RevertPlan, state: dict, now: datetime) -> dict:
        state["context"]["_now"] = now
        state = saga.advance(self._steps(inputs, plan), state, now)
        state["context"].pop("_now", None)
        self.store.save(inputs.dataset_id, state)
        return state

    def _sync_expectation(self, inputs: FixInputs, plan: RevertPlan, now: datetime) -> dict:
        """When the controller applies the merged change: now, after a deny window, or at its next reconcile."""
        for controller in self._owners(inputs, plan):
            held = active_deny(inputs.windows, controller.name, controller.app, now)
            if held and not held.window.manual_sync:
                return {"waiting": True, "at": held.ends.astimezone(timezone.utc).isoformat(),
                        "why": f"A deny sync window holds {controller.name} until {held.ends.isoformat()}; manual sync is off, "
                               "so the merge applies when the window closes."}
            if controller.interval_seconds:
                prediction = predict_revert(controller, inputs.changes, now, inputs.windows)
                due = prediction.by if prediction else now
                return {"waiting": due > now, "at": due.astimezone(timezone.utc).isoformat(),
                        "why": f"{controller.name} applies the merge at its next reconcile, {due.isoformat()}."}
        return {"waiting": False, "at": now.astimezone(timezone.utc).isoformat(), "why": "The controller synced the merge (auto-sync)."}

    def _owners(self, inputs: FixInputs, plan: RevertPlan) -> list[SyncController]:
        return [item for item in inputs.controllers if plan.repository == item.path or plan.repository.startswith(item.path.rstrip("/") + "/")]

    def _plan(self, inputs: FixInputs, commit: str) -> RevertPlan:
        try:
            return plan_field_revert(commit, inputs.revisions, inputs.changes, self.safety().emergency_pattern)
        except PlanError as problem:
            raise NotFound("Git change", commit, str(problem)) from None

    def _action(self, plan: RevertPlan) -> Action:
        return Action(
            id=f"git-{plan.cause_commit}",
            step=ROLL_BACK,
            title=f"Revert {plan.cause_commit} on {plan.target} through a pull request",
            why=f"{plan.cause_commit} is the confirmed cause.",
            target=plan.target,
            repository=plan.repository,
            edits=tuple(FieldEdit(edit.field, edit.live_value, edit.restore_value) for edit in plan.edits),
            idempotency=IDEMPOTENT,
            reversible=True,
            reversibility="Revert the merge commit.",
            blast_radius="dependency",
            blast_radius_detail=plan.target,
        )

    def _context(self, inputs: FixInputs, route: str) -> GateContext:
        return GateContext(
            now=inputs.now,
            safety=self.safety(),
            changes=build_changes(inputs.revisions, []),
            controllers=inputs.controllers,
            logs=inputs.logs,
            metrics=inputs.metrics,
            incident_scope="dependency",
            approvers=self.roles().holders(APPROVE_ACTION),
            autonomy=lambda _step: GIT_AUTONOMY,
            sync_windows=inputs.windows,
            route=route,
            gitops_events=inputs.changes,
        )

    def _state(self, saga_id: str, inputs: FixInputs) -> dict:
        found = self.store.load(saga_id)
        if found is None or found[0] != inputs.dataset_id:
            raise NotFound("Git fix", saga_id, "Start one with POST /api/git-fix/runs.")
        return found[1]


def _closed(repository: GitRepository, context: dict) -> str:
    repository.close_pull_request(context["pull_request"])
    return f"Pull request #{context['pull_request']['number']} closed."
