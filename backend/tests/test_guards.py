"""One test per guard of the safety gate, on hand-made actions and changes."""
from datetime import datetime, timedelta, timezone

from chabagan.core.attribution.changes import COMMIT, Change, FieldChange
from chabagan.core.model import LogLine, MetricSeries, SyncController
from chabagan.core.planning.guards import (
    ALLOWED,
    HELD,
    HOLD,
    PASS,
    REFUSE,
    REFUSED,
    ApprovalGuard,
    AutonomyGuard,
    BlastRadiusGuard,
    EmergencyGuard,
    GateContext,
    GuardResult,
    HumanChangeGuard,
    IdempotencyGuard,
    SelfHealGuard,
    run_gate,
)
from chabagan.core.planning.ladder import IDEMPOTENT, NON_IDEMPOTENT, ROLL_BACK, Action, FieldEdit
from chabagan.core.planning.safety_config import SafetyConfig

NOW = datetime(2026, 12, 3, 2, 5, tzinfo=timezone.utc)
TARGET = "DestinationRule/orders"
SAFETY = SafetyConfig(timedelta(minutes=30), "^EMERGENCY-", "(^|[^a-z])bot@", ("/status$",))


def _change(author="dev@example.test", minutes_ago=60, message="tune pool", emergency=False) -> Change:
    at = NOW - timedelta(minutes=minutes_ago)
    return Change(
        COMMIT, "c1", "DestinationRule", "orders", "infra/mesh", "dr.yaml", author, message, emergency, at, None, None,
        (FieldChange("maxConnections", "100", "10", "R1"),),
    )


def _action(idempotency=IDEMPOTENT, reversible=True, blast="dependency") -> Action:
    return Action(
        "P1-A1", ROLL_BACK, "roll back", "why", TARGET, "infra/mesh", (FieldEdit("maxConnections", "10", "100"),),
        idempotency, reversible, "re-apply", blast, "orders",
    )


def _context(changes=(), controllers=(), logs=(), metrics=(), scope="dependency", level="L3") -> GateContext:
    return GateContext(NOW, SAFETY, list(changes), list(controllers), list(logs), list(metrics), scope, ["sre_on_call"], lambda step: level)


def test_human_change_guard_holds_a_recent_human_change_and_passes_a_bot_or_old_one():
    assert HumanChangeGuard().check(_action(), _context([_change(minutes_ago=5)]), []).outcome == HOLD
    assert HumanChangeGuard().check(_action(), _context([_change(minutes_ago=45)]), []).outcome == PASS
    assert HumanChangeGuard().check(_action(), _context([_change(author="ci-bot@example.test", minutes_ago=5)]), []).outcome == PASS


def test_emergency_guard_holds_on_the_pattern_or_the_declared_flag():
    assert EmergencyGuard().check(_action(), _context([_change(message="EMERGENCY-7: cap")]), []).outcome == HOLD
    assert EmergencyGuard().check(_action(), _context([_change(emergency=True)]), []).outcome == HOLD
    assert EmergencyGuard().check(_action(), _context([_change(message="hotfix: cap")]), []).outcome == PASS


def test_self_heal_guard_refuses_and_cites_both_writers():
    argo = SyncController("argocd", "mesh-app", "infra/mesh", True, 30)
    log = LogLine("L1", NOW, "argocd-controller", "info", '{"msg": "self-heal", "resource": "DestinationRule/orders"}', None)
    metric = MetricSeries("M1", "argocd_app_sync_total", {"app": "mesh-app"}, NOW, NOW, 6)

    result = SelfHealGuard().check(_action(), _context(controllers=[argo], logs=[log], metrics=[metric]), [])

    assert result.outcome == REFUSE and "argocd" in result.reason and result.evidence == ("L1", "M1")
    no_heal = SyncController("argocd", "mesh-app", "infra/mesh", False, None)
    assert SelfHealGuard().check(_action(), _context(controllers=[no_heal]), []).outcome == PASS


def test_idempotency_guard_holds_what_cannot_safely_run_twice():
    assert IdempotencyGuard().check(_action(NON_IDEMPOTENT, False), _context(), []).outcome == HOLD
    assert IdempotencyGuard().check(_action(), _context(), []).outcome == PASS


def test_blast_radius_guard_holds_an_action_wider_than_the_incident():
    assert BlastRadiusGuard().check(_action(blast="service"), _context(scope="pod"), []).outcome == HOLD
    assert BlastRadiusGuard().check(_action(blast="pod"), _context(scope="dependency"), []).outcome == PASS


def test_approval_guard_asks_only_when_another_guard_held():
    held = [GuardResult("idempotency", HOLD, "x")]
    assert ApprovalGuard().check(_action(), _context(), held).outcome == HOLD
    assert ApprovalGuard().check(_action(), _context(), []).outcome == PASS


def test_the_gate_names_each_guard_and_a_refusal_wins_over_a_hold():
    argo = SyncController("argocd", "mesh-app", "infra/mesh", True, 30)

    assert run_gate(_action(), _context()).outcome == ALLOWED
    assert run_gate(_action(), _context([_change(minutes_ago=5)])).outcome == HELD
    decision = run_gate(_action(), _context([_change(minutes_ago=5)], controllers=[argo]))
    assert decision.outcome == REFUSED
    assert [result.guard for result in decision.results] == [
        "human-change", "emergency-change", "self-heal-controller", "sync-window", "idempotency", "blast-radius", "autonomy", "approval",
    ]


def test_autonomy_guard_holds_below_l3_and_says_what_a_person_must_do():
    assert AutonomyGuard().check(_action(), _context(level="L3"), []).outcome == PASS
    assert "approves this exact action" in AutonomyGuard().check(_action(), _context(level="L2"), []).reason
    assert "only suggests" in AutonomyGuard().check(_action(), _context(level="L1"), []).reason


def test_sync_window_guard_holds_while_a_deny_window_pauses_the_controller_and_self_heal_does_not_refuse():
    from dataclasses import replace as changed

    from chabagan.core.git_remediation.sync_windows import parse_windows
    from chabagan.core.planning.guards import GIT, SyncWindowGuard

    argo = SyncController("argocd", "mesh-app", "infra/mesh", True, 30)
    window = parse_windows([{"controller": "argocd", "kind": "deny", "schedule": "0 1 * * *", "duration": "3h",
                             "applications": ["mesh-app"], "timezone": "Asia/Dhaka"}])
    paused = changed(_context(controllers=[argo]), sync_windows=window)  # NOW is 08:05 in Dhaka: outside the window
    inside = changed(paused, now=datetime(2026, 12, 2, 20, 5, tzinfo=timezone.utc))  # 02:05 in Dhaka: inside it

    assert SyncWindowGuard().check(_action(), paused, []).outcome == PASS
    assert SyncWindowGuard().check(_action(), inside, []).outcome == HOLD
    assert "merged fix applies only after" in SyncWindowGuard().check(_action(), changed(inside, route=GIT), []).reason
    assert SelfHealGuard().check(_action(), inside, []).outcome == PASS  # the window pauses self-heal: no false refusal
    assert SelfHealGuard().check(_action(), paused, []).outcome == REFUSE
    assert SelfHealGuard().check(_action(), changed(paused, route=GIT), []).outcome == PASS  # Git fixes are applied, not fought
