"""The platform's own next steps: the agent starts on a new incident, the plan follows a person's confirmation."""
from chabagan.core.automation import Automation
from chabagan.core.incidents import history as h
from chabagan.core.incidents.lifecycle import Status

from incident_setup import MACHINE, SRE, confirm_cause, opened
from test_agent import Platform


def _automated(database) -> Platform:
    platform = Platform(database)
    platform.incidents.listeners = [*platform.incidents.listeners, Automation(platform.incidents, platform.runner)]
    return platform


def test_a_new_incident_starts_the_agent_by_itself(fresh_database):
    platform = _automated(fresh_database)

    incident_id = opened(platform.incidents, "A")

    (run,) = platform.store.runs(incident_id)
    assert run.started_by == MACHINE and run.status == "queued"
    started = [event for event in platform.incidents.incident(incident_id).events if event.event_type == h.AGENT_STARTED]
    assert started and started[0].actor == MACHINE


def test_a_confirmed_cause_gets_its_plan_without_a_click_and_nothing_is_approved(fresh_database):
    platform = _automated(fresh_database)
    incident_id = opened(platform.incidents, "A")

    confirm_cause(platform.incidents, incident_id)

    incident = platform.incidents.incident(incident_id)
    plan_event = next(event for event in incident.events if event.event_type == h.PLAN_PROPOSED)
    assert plan_event.actor == MACHINE and incident.plan is not None
    assert incident.status is Status.AWAITING_APPROVAL  # the held rollback waits for a person
    assert not any(event.event_type == h.ACTION_APPROVED for event in incident.events)


def test_with_the_kill_switch_on_nothing_starts_by_itself(fresh_database):
    platform = _automated(fresh_database)
    platform.store.set_kill_switch(True, SRE, "sre_on_call", "maintenance", platform.clock.now())

    incident_id = opened(platform.incidents, "A")

    assert platform.store.runs(incident_id) == []
