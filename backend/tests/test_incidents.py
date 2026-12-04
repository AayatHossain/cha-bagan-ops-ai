"""Step 8: detection, the incident record, its lifecycle and its history (statement Sections 3, 8 and 9)."""
from datetime import timedelta

import pytest

from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import ConcurrentChange, NotFound, NotPermitted, TransitionNotAllowed
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.incident import NO_CAUSE, PROPOSED, rebuild
from chabagan.core.incidents.lifecycle import ALLOWED_MOVES, Status, check_move

from fakes import ScriptedReasoner
from incident_setup import OWNER, SRE, WALL_START, incident_service, opened


@pytest.fixture
def service(fresh_database, config):
    return incident_service(fresh_database, config)


def _types(incident) -> list[str]:
    return [event.event_type for event in incident.events]


def test_replaying_a_opens_an_incident_and_records_how_it_was_reached(service, fresh_database):
    incident = service.incident(opened(service, "A"))

    assert _types(incident)[:4] == [h.INCIDENT_DETECTED, h.INDICATOR_COMPUTED, h.STATUS_CHANGED, h.CAUSE_ATTRIBUTED]
    assert incident.status is Status.ATTRIBUTED
    assert incident.notify == "page" and "Tier 1 fired" in incident.detection_reason
    # The platform's cause is a proposal until a human confirms it.
    assert incident.cause_state == PROPOSED and incident.cause["change_event"] == "a41f9c2"
    assert incident.indicator["user_visible_errors"] == 4260 and incident.indicator["fired_tiers"]
    assert {event.actor for event in incident.events} == {"auto-agent"}
    (page,) = SqliteNotifier(fresh_database).list()
    assert (page["kind"], page["incident_id"]) == ("page", incident.id)


def test_the_corrected_b_raises_a_ticket_not_a_page(service):
    incident = service.incident(opened(service, "B"))

    assert incident.notify == "ticket"
    assert "No ladder tier fired" in incident.detection_reason
    assert incident.lead_finding["population"] == "canary"


def test_a_crashing_pod_with_no_budget_burn_is_still_raised(service):
    incident = service.incident(opened(service, "E"))

    assert incident.notify == "ticket"
    assert incident.lead_finding["pod"] == "payments-api-7d9f8c6b5-x4k2p"
    assert incident.status is Status.NEEDS_REVIEW and incident.cause is None


def test_replaying_the_same_failure_again_opens_no_duplicate(service):
    first = opened(service, "A")

    (again,) = service.replay("corrected/A", SRE)

    assert again.already_open and again.incident_id == first
    assert len(service.incidents()) == 1
    assert _types(service.incident(first))[-1] == h.INDICATOR_COMPUTED


def test_the_incident_and_its_history_survive_a_restart(fresh_database, config):
    incident_id = opened(incident_service(fresh_database, config), "A")

    restarted = incident_service(fresh_database, config)

    incident = restarted.incident(incident_id)
    assert incident.status is Status.ATTRIBUTED and len(incident.events) == 5


def test_the_state_is_rebuilt_from_the_stored_events(service, fresh_database):
    incident_id = opened(service, "A")

    events = SqliteAuditStore(fresh_database).incident_events(incident_id)

    assert [event.sequence for event in events] == [1, 2, 3, 4, 5]
    assert rebuild(events).status is Status.ATTRIBUTED
    assert rebuild(events[:3]).status is Status.ATTRIBUTING  # the record at any point in its history


def test_a_model_outage_leaves_the_observations_and_routes_to_manual_review(fresh_database, config):
    service = incident_service(fresh_database, config, ScriptedReasoner(unavailable="the model service answered HTTP 503"))

    incident = service.incident(opened(service, "A"))

    assert incident.status is Status.NEEDS_REVIEW and incident.cause_state == NO_CAUSE
    assert "HTTP 503" in incident.reasoning["failure"]
    assert "waits for manual review" in incident.events[-2].note
    assert incident.indicator["user_visible_errors"] == 4260 and incident.findings  # nothing was lost


def test_unknown_identifiers_are_reported_never_substituted(service):
    with pytest.raises(NotFound, match="INC-404"):
        service.incident("INC-404")
    with pytest.raises(NotFound, match="corrected/Z"):
        service.replay("corrected/Z", SRE)
    with pytest.raises(NotFound, match="nobody"):
        service.replay("corrected/A", "nobody")
    with pytest.raises(NotFound):
        service.history("PLAN-404")


def test_a_role_without_the_permission_is_refused(service):
    with pytest.raises(NotPermitted, match="service_owner") as refusal:
        service.replay("corrected/A", OWNER)

    assert "sre_on_call" in refusal.value.detail  # who does hold the permission
    assert service.incidents() == []


def test_a_closed_failure_that_returns_is_a_new_incident_linked_to_the_old_one(service, fresh_database):
    first = opened(service, "A")
    _force_resolved(fresh_database, service.incident(first))

    (decision,) = service.replay("corrected/A", SRE)

    assert decision.incident_id != first and decision.recurrence_of == first
    assert service.incident(decision.incident_id).recurrence_of == first


def test_incidents_can_be_filtered(service):
    opened(service, "A")
    opened(service, "E")

    assert [incident.status for incident in service.incidents(status="NEEDS_REVIEW")] == [Status.NEEDS_REVIEW]
    assert len(service.incidents(service="payments-api")) == 2
    assert service.incidents(service="ledger-service") == []


def test_history_can_be_read_per_incident(service):
    incident_id = opened(service, "A")

    assert [event.sequence for event in service.history(incident_id)] == [1, 2, 3, 4, 5]


def test_a_write_based_on_a_stale_read_is_refused(service, fresh_database):
    incident = service.incident(opened(service, "A"))
    store = SqliteAuditStore(fresh_database)
    stale = HistoryEvent(incident.id, incident.id, h.STATUS_CHANGED, SRE, "sre_on_call", WALL_START, "late")

    with pytest.raises(ConcurrentChange):
        store.append([stale], expected_count=2)
    assert len(store.incident_events(incident.id)) == 5


@pytest.mark.parametrize("current", list(Status))
def test_only_the_moves_in_the_lifecycle_table_are_possible(current):
    for target in Status:
        if target in ALLOWED_MOVES[current]:
            check_move(current, target)
        else:
            with pytest.raises(TransitionNotAllowed, match=f"{current.value} cannot move to {target.value}"):
                check_move(current, target)


def test_resolved_is_reached_only_from_verifying():
    assert [status for status in Status if Status.RESOLVED in ALLOWED_MOVES[status]] == [Status.VERIFYING]


def _force_resolved(database, incident) -> None:
    """Write a closure directly to the history; the commands that close an incident come in a later step."""
    event = HistoryEvent(
        incident.id, incident.id, h.INCIDENT_RESOLVED, SRE, "sre_on_call", WALL_START + timedelta(minutes=5),
        "closed for the test", status_before=incident.status.value, status_after=Status.RESOLVED.value,
    )
    SqliteAuditStore(database).append([event], expected_count=len(incident.events))
