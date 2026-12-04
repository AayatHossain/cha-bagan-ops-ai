"""Step 13: verify the recovery, escalate a failed fix, and let a person close (statement R5, R6, Section 9)."""
import pytest

from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import NotPermitted, TransitionNotAllowed, VerificationRequired
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.planning.ladder import FALL_BACK, RETRY, ROLL_BACK
from chabagan.core.remediation.service import ActionRequest
from chabagan.settings import shipped_config

from fakes import FixedClock
from incident_setup import MACHINE, SRE, WALL_START, incident_service, plan_action, planned, remediation_service


@pytest.fixture
def config():
    return load_slo_config(shipped_config("slo.yaml"))


@pytest.fixture
def incidents(fresh_database, config):
    return incident_service(fresh_database, config, clock=FixedClock(WALL_START))


@pytest.fixture
def remediation(incidents, fresh_database):
    return remediation_service(incidents, fresh_database)


def _run(incidents, remediation, incident, step: str, key: str, actor: str = SRE):
    """Approve the action if it is held, run it, and let the worker apply and verify it."""
    action = plan_action(incident, step)
    if incident.action_states[action["id"]]["state"] == "held":
        incidents.decide_action(incident.id, SRE, "approve", action["id"], "checked")
    remediation.request_action(incident.id, ActionRequest(actor, incident.plan["id"], action["id"], key))
    remediation.run_pending()
    return incidents.incident(incident.id)


def test_the_whole_chain_runs_from_replay_to_closure_with_the_budget_used(incidents, remediation, fresh_database, config):
    incident = _run(incidents, remediation, planned(incidents, "A"), ROLL_BACK, "a-1")
    assert incident.status is Status.VERIFYING and incident.recovery_verified
    assert incident.verifications[-1]["simulated"] and incident.verifications[-1]["error_rate"] == 0

    closed = remediation.close(incident.id, SRE, "pool restored")

    assert closed.status is Status.RESOLVED
    budget = closed.closures[0]["budget_used"]
    assert budget["failed_requests"] == 4260 and budget["consumed_fraction"] == pytest.approx(0.0164, abs=0.0001)
    # The budget used survives a restart.
    restarted = incident_service(fresh_database, config, clock=FixedClock(WALL_START))
    assert restarted.incident(incident.id).closures[0]["budget_used"] == budget


def test_an_action_that_does_not_restore_the_indicator_leaves_the_incident_open(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "A"), RETRY, "a-retry")

    assert incident.status is Status.PLANNING and not incident.recovery_verified
    assert "Not recovered" in incident.events[-1].note and incident.verifications[-1]["error_rate"] > 0.1


def test_a_second_fix_that_fails_escalates_instead_of_looping(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "A"), RETRY, "a-retry-1")
    replanned = incidents.propose_plan(incident.id, SRE)

    escalated = _run(incidents, remediation, replanned, RETRY, "a-retry-2")

    assert escalated.status is Status.ESCALATED
    assert "stops trying" in escalated.escalation["reason"] and escalated.escalation["evidence"]


def test_closing_without_a_recorded_recovery_is_refused_and_the_refusal_is_recorded(incidents, remediation):
    incident = planned(incidents, "A")

    with pytest.raises(VerificationRequired):
        remediation.close(incident.id, SRE, None)

    after = incidents.incident(incident.id)
    assert after.status is Status.AWAITING_APPROVAL
    assert (after.events[-1].event_type, after.events[-1].data["kind"]) == (h.ACTION_REFUSED, "closure")


def test_an_incident_still_burning_cannot_be_closed(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "A"), RETRY, "a-retry")

    with pytest.raises(VerificationRequired):
        remediation.close(incident.id, SRE, "looks fine to me")


def test_the_machine_never_closes_an_incident(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "A"), ROLL_BACK, "a-1")

    with pytest.raises(NotPermitted):
        remediation.close(incident.id, MACHINE, None)


def test_a_canary_fall_back_run_by_the_platform_recovers(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "B"), FALL_BACK, "b-1", actor=MACHINE)

    assert incident.recovery_verified and incident.verifications[-1]["healed"] == "canary"
    assert incident.executions[0]["requested_by"] == MACHINE  # allowed by the gate: no approval needed


def test_a_reopened_incident_keeps_its_first_closure(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "A"), ROLL_BACK, "a-1")
    remediation.close(incident.id, SRE, None)

    reopened = remediation.reopen(incident.id, SRE, "the overflow came back")

    assert reopened.status in (Status.ATTRIBUTED, Status.NEEDS_REVIEW)
    assert len(reopened.closures) == 1 and h.INCIDENT_RESOLVED in [event.event_type for event in reopened.events]


def test_a_closed_incident_cannot_be_closed_or_verified_again(incidents, remediation):
    incident = _run(incidents, remediation, planned(incidents, "A"), ROLL_BACK, "a-1")
    remediation.close(incident.id, SRE, None)

    with pytest.raises(TransitionNotAllowed, match="RESOLVED"):
        remediation.close(incident.id, SRE, None)
    with pytest.raises(TransitionNotAllowed, match="RESOLVED"):
        remediation.verify(incident.id, SRE)
