"""Step 9: the operator confirms, corrects or declines the platform's cause (statement Sections 7, 9, 11 and 12)."""
import pytest

from chabagan.core.incidents import history as h
from chabagan.core.incidents.cause_review import CauseReview
from chabagan.core.incidents.errors import InvalidInput, NotFound, NotPermitted, TransitionNotAllowed
from chabagan.core.incidents.incident import CONFIRMED, CORRECTED, DECLINED, NO_CAUSE, PROPOSED
from chabagan.core.incidents.lifecycle import Status

from fakes import ScriptedReasoner
from incident_setup import MACHINE, MANAGER, SRE, incident_service, opened

# The worked request of Section 12, for the cause the platform proposes in scenario A.
WORKED_BODY = dict(
    object_kind="DestinationRule",
    object_name="ledger-service",
    field="trafficPolicy.connectionPool.tcp.maxConnections",
    previous_value="200",
    current_value="20",
    change_event="a41f9c2",
    ruled_out=(
        "ledger-service pod failure: all 8 replicas Ready, no restarts in window",
        "client-side timeout: p99 latency 380ms, no deadline breach in traces",
    ),
)
# Scenario C has no proposed cause; a reviewer names the rate-limit change.
RATE_LIMIT = dict(
    object_kind="EnvoyFilter",
    object_name="gateway-local-ratelimit",
    field="token_bucket.tokens_per_fill",
    previous_value="150",
    current_value="70",
    change_event="e19b7d3",
)


@pytest.fixture
def service(fresh_database, config):
    return incident_service(fresh_database, config)


def _review(actor: str = SRE, **values) -> CauseReview:
    return CauseReview(actor=actor, **values)


def _types(incident) -> list[str]:
    return [event.event_type for event in incident.events]


def test_the_worked_request_confirms_the_proposed_cause(service):
    incident_id = opened(service, "A")

    incident = service.review_cause(incident_id, _review(**WORKED_BODY))

    assert incident.status is Status.ATTRIBUTED and incident.cause_state == CONFIRMED
    assert incident.cause["change_event"] == "a41f9c2"
    last = incident.events[-1]
    assert (last.event_type, last.actor, last.role) == (h.CAUSE_ATTRIBUTED, SRE, "sre_on_call")
    assert incident.cause_review["ruled_out"] == list(WORKED_BODY["ruled_out"])


def test_confirming_without_ruled_out_keeps_the_platforms_alternatives(service):
    incident_id = opened(service, "A")

    incident = service.review_cause(incident_id, _review(**{**WORKED_BODY, "ruled_out": ()}))

    assert incident.cause_state == CONFIRMED and incident.cause_review["ruled_out"]


def test_a_correction_is_saved_with_who_and_why(service):
    incident_id = opened(service, "A")
    earlier = dict(WORKED_BODY, change_event="7c21e0b", previous_value="100", current_value="200")

    incident = service.review_cause(incident_id, _review(**earlier, reason="the earlier commit is the one to revert"))

    assert incident.cause_state == CORRECTED and incident.cause["change_event"] == "7c21e0b"
    last = incident.events[-1]
    assert last.data["replaces"]["change_event"] == "a41f9c2"  # the platform's proposal stays on record
    assert "the earlier commit" in last.note and last.actor == SRE


def test_overriding_the_platform_needs_a_reason(service):
    incident_id = opened(service, "A")
    earlier = dict(WORKED_BODY, change_event="7c21e0b", previous_value="100", current_value="200")

    with pytest.raises(InvalidInput, match="reason"):
        service.review_cause(incident_id, _review(**earlier))


def test_a_reviewer_names_the_cause_of_an_incident_in_review(service):
    incident_id = opened(service, "C")
    assert service.incident(incident_id).status is Status.NEEDS_REVIEW

    incident = service.review_cause(incident_id, _review(**RATE_LIMIT, ruled_out=("ledger-service: no upstream errors",)))

    assert incident.status is Status.ATTRIBUTED and incident.cause_state == CORRECTED
    assert [event.status_after for event in incident.events[-2:]] == ["ATTRIBUTING", "ATTRIBUTED"]


def test_a_cause_named_in_review_needs_a_ruled_out_alternative(service):
    incident_id = opened(service, "C")

    with pytest.raises(InvalidInput, match="ruled_out"):
        service.review_cause(incident_id, _review(**RATE_LIMIT))


def test_declining_sends_the_incident_back_to_review(service):
    incident_id = opened(service, "A")

    incident = service.review_cause(incident_id, _review(decision="decline", reason="the traces do not reach ledger-service"))

    assert incident.status is Status.NEEDS_REVIEW and incident.cause_state == DECLINED and incident.cause is None
    last = incident.events[-1]
    assert last.event_type == h.CAUSE_DECLINED and last.data["declined_cause"]["change_event"] == "a41f9c2"


def test_after_a_model_outage_a_reviewer_can_ask_the_platform_to_try_again(fresh_database, config):
    down = incident_service(fresh_database, config, ScriptedReasoner(unavailable="the model service answered HTTP 503"))
    incident_id = opened(down, "A")
    assert down.incident(incident_id).cause_state == NO_CAUSE

    incident = incident_service(fresh_database, config).review_cause(incident_id, _review(decision="retry"))

    assert incident.status is Status.ATTRIBUTED and incident.cause_state == PROPOSED  # still a proposal
    assert _types(incident)[-2:] == [h.STATUS_CHANGED, h.CAUSE_ATTRIBUTED]
    assert incident.events[-2].actor == SRE and incident.events[-1].actor == MACHINE


@pytest.mark.parametrize(
    "change, refusal",
    [
        ({"change_event": "zzz9999"}, NotFound),  # a change that never happened
        ({"object_name": "payments-api"}, NotFound),  # an object the change did not touch
        ({"field": "spec.replicas"}, NotFound),
        ({"current_value": "10"}, InvalidInput),  # values that differ from the history
    ],
)
def test_a_cause_that_is_not_in_the_change_history_is_refused(service, change, refusal):
    incident_id = opened(service, "A")

    with pytest.raises(refusal):
        service.review_cause(incident_id, _review(**{**WORKED_BODY, **change}))
    assert service.incident(incident_id).cause_state == PROPOSED  # nothing changed


def test_evidence_links_must_exist(service):
    incident_id = opened(service, "A")

    with pytest.raises(NotFound, match="LOG-NOPE"):
        service.review_cause(incident_id, _review(**WORKED_BODY, evidence=("LOG-NOPE",)))


def test_missing_fields_are_named(service):
    incident_id = opened(service, "A")

    with pytest.raises(InvalidInput, match="field, previous_value"):
        service.review_cause(incident_id, _review(**{**WORKED_BODY, "field": "", "previous_value": None}))
    with pytest.raises(InvalidInput, match="reason"):
        service.review_cause(incident_id, _review(decision="decline"))


def test_the_machine_never_confirms_its_own_cause(service):
    incident_id = opened(service, "A")

    with pytest.raises(NotPermitted, match="confirm cause"):
        service.review_cause(incident_id, _review(MACHINE, **WORKED_BODY))
    with pytest.raises(NotPermitted):
        service.review_cause(incident_id, _review(MANAGER, **WORKED_BODY))


@pytest.mark.parametrize(
    "scenario, values",
    [("C", {"decision": "decline", "reason": "x"}), ("A", {"decision": "retry"})],
)
def test_an_answer_the_status_does_not_allow_is_refused_and_names_the_status(service, scenario, values):
    incident_id = opened(service, scenario)
    status = service.incident(incident_id).status

    with pytest.raises(TransitionNotAllowed, match=status.value):
        service.review_cause(incident_id, _review(**values))
    assert service.incident(incident_id).status is status
