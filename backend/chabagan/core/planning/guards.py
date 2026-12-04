"""The safety gate (Chain of Responsibility): separate guards, in the order Section 19 gives.

    human change in the hold time -> emergency commit -> self-healing controller
    -> idempotency -> blast radius -> autonomy -> approval

Each guard answers on its own: pass, hold (a human must approve) or refuse (it
must not run this way, even with approval). Every answer names its guard, so a
refusal always says which rule stopped the action. A new guard is a new class
in GUARDS; the others do not change. The sync-window guard joins the list in
step 21.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Callable, Protocol, Sequence

from chabagan.core.attribution.changes import COMMIT, Change, live_changes
from chabagan.core.impact.blast_radius import CONFINED_SCOPES, DEPENDENCY, SERVICE
from chabagan.core.model import LogLine, MetricSeries, SyncController
from chabagan.core.planning.ladder import ESCALATE, IDEMPOTENT, Action
from chabagan.core.planning.safety_config import SafetyConfig

PASS, HOLD, REFUSE = "pass", "hold", "refuse"
ALLOWED, HELD, REFUSED = "allowed", "held", "refused"

# Narrowest first. An action may not reach wider than the incident's own blast radius without approval.
SCOPE_ORDER = (*CONFINED_SCOPES, DEPENDENCY, SERVICE)


@dataclass(frozen=True)
class GuardResult:
    guard: str
    outcome: str  # PASS, HOLD or REFUSE
    reason: str
    evidence: tuple[str, ...] = ()  # record ids that back the reason

    def record(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class GateContext:
    now: datetime  # the replay's clock, so ages read as they would have at the time
    safety: SafetyConfig
    changes: Sequence[Change]
    controllers: Sequence[SyncController]
    logs: Sequence[LogLine]
    metrics: Sequence[MetricSeries]
    incident_scope: str
    approvers: Sequence[str]  # the roles that may approve a held action
    autonomy: Callable[[str], str] = lambda step: "L3"  # the autonomy level of each ladder step on this incident

    def live_changes_on(self, target: str) -> list[Change]:
        return [change for change in live_changes(self.changes, self.now) if change.object_ref == target and change.kind == COMMIT]


@dataclass(frozen=True)
class GateDecision:
    outcome: str  # ALLOWED, HELD or REFUSED
    results: tuple[GuardResult, ...]

    @property
    def stopping(self) -> list[GuardResult]:
        """The guards that held or refused the action."""
        return [result for result in self.results if result.outcome != PASS]

    def record(self) -> dict:
        return {"outcome": self.outcome, "results": [result.record() for result in self.results]}


class Guard(Protocol):
    name: str

    def check(self, action: Action, context: GateContext, earlier: Sequence[GuardResult]) -> GuardResult: ...


class HumanChangeGuard:
    name = "human-change"

    def check(self, action, context, earlier):
        hold = context.safety.human_change_hold
        recent = [
            change
            for change in context.live_changes_on(action.target)
            if context.safety.is_human(change.author) and context.now - change.committed_at < hold
        ]
        if not recent:
            return GuardResult(self.name, PASS, f"No human changed {action.target} in the last {_minutes(hold)} minutes.")
        change = max(recent, key=lambda item: item.committed_at)
        age = _minutes(context.now - change.committed_at)
        return GuardResult(
            self.name,
            HOLD,
            f"{change.author} changed {action.target} {age} minutes ago (commit {change.id}). "
            f"A human's change younger than {_minutes(hold)} minutes is not reverted automatically.",
            (change.id,),
        )


class EmergencyGuard:
    name = "emergency-change"

    def check(self, action, context, earlier):
        declared = [
            change
            for change in context.live_changes_on(action.target)
            if context.safety.is_emergency(change.message, change.is_emergency)
        ]
        if not declared:
            return GuardResult(self.name, PASS, f"No live change on {action.target} is a declared emergency.")
        change = declared[-1]
        return GuardResult(
            self.name,
            HOLD,
            f"Commit {change.id} is a declared emergency (\"{change.message}\" matches {context.safety.emergency_pattern}). "
            "It is proposed for review, never reverted automatically.",
            (change.id,),
        )


class SelfHealGuard:
    name = "self-heal-controller"

    def check(self, action, context, earlier):
        owner = next(
            (item for item in context.controllers if item.self_heal and action.repository and _owns(item, action.repository)),
            None,
        )
        if owner is None:
            return GuardResult(self.name, PASS, f"No self-healing controller owns {action.target}.")
        within = f" within {owner.revert_within_seconds} seconds" if owner.revert_within_seconds else ""
        return GuardResult(
            self.name,
            REFUSE,
            f"{owner.name} (app {owner.app}) self-heals {owner.path} and reverts any out-of-band change{within}. "
            f"A direct change to {action.target} would be undone and the two controllers would fight over it. "
            "Change it through Git instead.",
            tuple(_contention_evidence(owner, action.target, context)),
        )


class IdempotencyGuard:
    name = "idempotency"

    def check(self, action, context, earlier):
        if action.idempotency == IDEMPOTENT and action.reversible:
            return GuardResult(self.name, PASS, "Idempotent and reversible.")
        return GuardResult(self.name, HOLD, f"{action.idempotency.capitalize()}: {action.reversibility}")


class BlastRadiusGuard:
    name = "blast-radius"

    def check(self, action, context, earlier):
        if _rank(action.blast_radius) <= _rank(context.incident_scope):
            return GuardResult(self.name, PASS, f"Reaches no further than the incident ({action.blast_radius_detail}).")
        return GuardResult(
            self.name,
            HOLD,
            f"Reaches a {action.blast_radius} ({action.blast_radius_detail}), wider than the incident's {context.incident_scope}.",
        )


class AutonomyGuard:
    name = "autonomy"

    def check(self, action, context, earlier):
        level = context.autonomy(action.step)
        if level == "L3":
            return GuardResult(self.name, PASS, "Autonomy L3: the platform may act within the guardrails.")
        if level == "L2":
            return GuardResult(self.name, HOLD, "Autonomy L2: it runs only after a person approves this exact action.")
        return GuardResult(self.name, HOLD, f"Autonomy {level}: the platform only suggests; a person approves and runs it.")


class ApprovalGuard:
    name = "approval"

    def check(self, action, context, earlier):
        stopped = [result.guard for result in earlier if result.outcome == HOLD]
        if not stopped:
            return GuardResult(self.name, PASS, "No guard asked for approval; it may run without one.")
        return GuardResult(
            self.name,
            HOLD,
            f"Needs approval from {' or '.join(context.approvers)} because of: {', '.join(stopped)}.",
        )


GUARDS: tuple[Guard, ...] = (
    HumanChangeGuard(),
    EmergencyGuard(),
    SelfHealGuard(),
    IdempotencyGuard(),
    BlastRadiusGuard(),
    AutonomyGuard(),
    ApprovalGuard(),
)


def run_gate(action: Action, context: GateContext, guards: Sequence[Guard] = GUARDS) -> GateDecision:
    """Ask every guard, in order. Handing the incident to a human needs no gate."""
    if action.step == ESCALATE:
        return GateDecision(ALLOWED, (GuardResult("gate", PASS, "Handing the incident to a human changes nothing."),))
    results: list[GuardResult] = []
    for guard in guards:
        if guard.name in _OBJECT_GUARDS and not action.changes_an_object:
            continue  # these guards are about the object an action changes
        results.append(guard.check(action, context, results))
    outcomes = {result.outcome for result in results}
    outcome = REFUSED if REFUSE in outcomes else HELD if HOLD in outcomes else ALLOWED
    return GateDecision(outcome, tuple(results))


_OBJECT_GUARDS = {HumanChangeGuard.name, EmergencyGuard.name, SelfHealGuard.name}


def _owns(controller: SyncController, repository: str) -> bool:
    return repository == controller.path or repository.startswith(controller.path.rstrip("/") + "/")


def _contention_evidence(controller: SyncController, target: str, context: GateContext) -> list[str]:
    """Log lines about the object and the controller's own counters: the record of the two writers."""
    logs = [line.id for line in context.logs if target in {str(value) for value in line.fields.values()}]
    metrics = [series.id for series in context.metrics if controller.app in series.labels.values()]
    return [*logs, *metrics]


def _rank(scope: str) -> int:
    return SCOPE_ORDER.index(scope) if scope in SCOPE_ORDER else len(SCOPE_ORDER)


def _minutes(length) -> int:
    return int(length.total_seconds() // 60)
