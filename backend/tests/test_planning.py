"""Step 11: the fix plan, the safety gate and approvals (statement R4, Decision 3, Sections 9 and 11)."""
import pytest

from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.incidents import history as h
from chabagan.core.incidents.cause_review import CauseReview
from chabagan.core.incidents.errors import (
    ActionNotPending,
    CauseNotConfirmed,
    InvalidInput,
    NotFound,
    NotPermitted,
    TransitionNotAllowed,
)
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.planning.ladder import ESCALATE, NON_IDEMPOTENT, RETRY, ROLL_BACK
from chabagan.settings import shipped_config

from fakes import FixedClock
from incident_setup import MACHINE, OWNER, SRE, WALL_START, incident_service, opened


@pytest.fixture
def clock():
    return FixedClock(WALL_START)


@pytest.fixture
def service(fresh_database, clock):
    return incident_service(fresh_database, load_slo_config(shipped_config("slo.yaml")), clock=clock)


def confirmed(service, scenario: str) -> str:
    """Replay a scenario and confirm the platform's cause, as the operator would."""
    incident = service.incident(opened(service, scenario))
    cause, field = incident.cause, incident.cause["fields"][0]
    service.review_cause(
        incident.id,
        CauseReview(
            actor=SRE, object_kind=cause["object_kind"], object_name=cause["object_name"], field=field["field"],
            previous_value=field["previous_value"], current_value=field["current_value"], change_event=cause["change_event"],
        ),
    )
    return incident.id


def _action(incident, step: str) -> dict:
    return next(action for action in incident.plan["actions"] if action["step"] == step)


def _stopping(action: dict) -> dict:
    return {result["guard"]: result["reason"] for result in action["gate"]["results"] if result["outcome"] != "pass"}


def test_the_plan_is_ordered_by_the_ladder_and_every_action_is_classified(service):
    incident = service.propose_plan(confirmed(service, "A"), SRE)

    levels = [action["level"] for action in incident.plan["actions"]]
    assert levels == sorted(levels) and incident.plan["actions"][-1]["step"] == ESCALATE
    for action in incident.plan["actions"]:
        assert action["idempotency"] and action["reversibility"] and action["blast_radius"]
    assert "restart" not in incident.plan["actions"][0]["title"].lower()


def test_a_rollback_of_a_human_change_minutes_ago_is_proposed_and_held(service):
    incident = service.propose_plan(confirmed(service, "A"), SRE)

    roll_back = _action(incident, ROLL_BACK)
    assert roll_back["gate"]["outcome"] == "held" and roll_back["target"] == "DestinationRule/ledger-service"
    reason = _stopping(roll_back)["human-change"]
    assert "farhana.akter@kolapata.example" in reason and "10 minutes ago" in reason
    assert incident.status is Status.AWAITING_APPROVAL
    assert h.APPROVAL_REQUESTED in [event.event_type for event in incident.events]


def test_once_the_hold_time_has_passed_the_same_rollback_may_run(service, clock):
    incident_id = confirmed(service, "A")
    clock.advance(minutes=21)  # the change is now 31 minutes old

    roll_back = _action(service.propose_plan(incident_id, SRE), ROLL_BACK)

    # The human-change hold is gone; only the autonomy level (L2 for a rollback) still asks for a person.
    assert set(_stopping(roll_back)) == {"autonomy", "approval"}


def test_an_emergency_change_by_a_human_22_minutes_ago_is_held_for_both_reasons(service):
    roll_back = _action(service.propose_plan(confirmed(service, "F"), SRE), ROLL_BACK)

    stopping = _stopping(roll_back)
    assert "tanvir.ahmed@kolapata.example" in stopping["human-change"] and "22 minutes ago" in stopping["human-change"]
    assert "EMERGENCY-1142" in stopping["emergency-change"]


def test_a_self_healing_controller_refuses_the_rollback_and_escalates_with_the_contention(service):
    incident = service.propose_plan(confirmed(service, "G"), SRE)

    roll_back = _action(incident, ROLL_BACK)
    reason = _stopping(roll_back)["self-heal-controller"]
    assert roll_back["gate"]["outcome"] == "refused" and "argocd" in reason and "infra/mesh" in reason
    assert incident.status is Status.ESCALATED
    refusal = next(event for event in incident.events if event.event_type == h.ACTION_REFUSED)
    assert refusal.data["guard"] == "self-heal-controller" and len(refusal.data["evidence"]) >= 2
    assert set(refusal.data["evidence"]) <= set(incident.escalation["evidence"])


def test_a_failed_fix_is_not_tried_again_and_the_incident_escalates(service):
    incident = service.propose_plan(confirmed(service, "H"), SRE)

    assert ROLL_BACK not in [action["step"] for action in incident.plan["actions"]]
    assert "not tried again" in incident.plan["notes"][0]
    assert incident.status is Status.ESCALATED and incident.escalation["evidence"]


def test_a_non_idempotent_action_is_held_with_the_approval_it_needs_and_why(service):
    retry = _action(service.propose_plan(confirmed(service, "A"), SRE), RETRY)

    assert retry["idempotency"] == NON_IDEMPOTENT and retry["gate"]["outcome"] == "held"
    stopping = _stopping(retry)
    assert "charge" in stopping["idempotency"] and "sre_on_call" in stopping["approval"]


def test_the_plan_states_which_reading_of_intent_it_took(service):
    incident = service.propose_plan(confirmed(service, "A"), SRE)

    assert "evidence only" in incident.plan["reading_taken"] or "No reading" in incident.plan["reading_taken"]


def test_a_cause_still_proposed_does_not_drive_a_plan(service):
    with pytest.raises(CauseNotConfirmed):
        service.propose_plan(opened(service, "A"), SRE)


def test_a_human_approves_a_held_action_and_the_machine_may_not(service):
    incident = service.propose_plan(confirmed(service, "A"), SRE)
    roll_back = _action(incident, ROLL_BACK)

    with pytest.raises(NotPermitted):
        service.decide_action(incident.id, MACHINE, "approve", roll_back["id"], None)
    approved = service.decide_action(incident.id, SRE, "approve", roll_back["id"], "the cap was a mistake")

    assert approved.action_states[roll_back["id"]] == {"state": "approved", "by": SRE, "reason": "the cap was a mistake"}
    assert approved.events[-1].event_type == h.ACTION_APPROVED
    with pytest.raises(ActionNotPending):
        service.decide_action(incident.id, SRE, "approve", roll_back["id"], None)


def test_a_rejection_needs_a_reason_and_is_recorded(service):
    incident = service.propose_plan(confirmed(service, "A"), SRE)
    retry = _action(incident, RETRY)

    with pytest.raises(InvalidInput):
        service.decide_action(incident.id, OWNER, "reject", retry["id"], "")
    rejected = service.decide_action(incident.id, OWNER, "reject", retry["id"], "charges must not be sent twice")

    assert rejected.action_states[retry["id"]]["state"] == "rejected"
    assert rejected.events[-1].event_type == h.ACTION_REFUSED and rejected.events[-1].actor == OWNER


def test_an_unknown_action_is_not_found(service):
    incident_id = service.propose_plan(confirmed(service, "A"), SRE).id

    with pytest.raises(NotFound):
        service.decide_action(incident_id, SRE, "approve", "INC-001-P1-A99", None)


def test_an_escalated_incident_cannot_be_approved_until_a_human_resumes_it(service):
    incident = service.propose_plan(confirmed(service, "G"), SRE)
    retry = _action(incident, RETRY)

    with pytest.raises(TransitionNotAllowed, match="ESCALATED"):
        service.decide_action(incident.id, SRE, "approve", retry["id"], None)
    resumed = service.resume(incident.id, SRE, "I will revert it in Git")

    assert resumed.status is Status.PLANNING
    assert "refused by the self-heal-controller guard" in resumed.events[-1].note  # the escalation reason is kept
    assert service.propose_plan(incident.id, SRE).plan["id"].endswith("-P2")


def test_a_human_can_escalate_with_a_reason(service):
    incident = service.propose_plan(confirmed(service, "A"), SRE)

    escalated = service.decide_action(incident.id, SRE, "escalate", None, "ledger team must decide")

    assert escalated.status is Status.ESCALATED and escalated.escalation["by"] == SRE
