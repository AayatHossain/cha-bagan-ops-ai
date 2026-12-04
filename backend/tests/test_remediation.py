"""Step 12: run an approved action once, through the outbox, with an audit record (statement R5, Section 12)."""

import pytest

from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import (
    ApprovalRequired,
    ConcurrentChange,
    InvalidInput,
    NotFound,
    RecentHumanChange,
    RefusedByGuard,
    TransitionNotAllowed,
)
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.planning.ladder import RETRY, ROLL_BACK
from chabagan.core.remediation.commands import ALREADY_APPLIED, APPLIED, ActionCommand
from chabagan.core.remediation.outbox import OutboxEntry
from chabagan.core.remediation.service import ActionRequest
from chabagan.settings import shipped_config

from fakes import FixedClock
from incident_setup import MACHINE, SRE, WALL_START, incident_service, plan_action, planned, remediation_service

TARGET = "DestinationRule/ledger-service"
MAX_CONNECTIONS = "trafficPolicy.connectionPool.tcp.maxConnections"


@pytest.fixture
def clock():
    return FixedClock(WALL_START)


@pytest.fixture
def incidents(fresh_database, clock):
    return incident_service(fresh_database, load_slo_config(shipped_config("slo.yaml")), clock=clock)


@pytest.fixture
def remediation(incidents, fresh_database):
    return remediation_service(incidents, fresh_database)


def _request(incident, action, key="key-1", actor=SRE) -> ActionRequest:
    return ActionRequest(actor=actor, plan_id=incident.plan["id"], action_id=action["id"], idempotency_key=key,
                         action=action["step"], target=action["target"])


def _approved_rollback(incidents, scenario="A"):
    incident = planned(incidents, scenario)
    roll_back = plan_action(incident, ROLL_BACK)
    return incidents.decide_action(incident.id, SRE, "approve", roll_back["id"], "checked with the author"), roll_back


def test_an_approved_rollback_runs_once_and_is_in_the_audit_trail_with_its_evidence(incidents, remediation, fresh_database):
    incident, roll_back = _approved_rollback(incidents)

    queued = remediation.request_action(incident.id, _request(incident, roll_back))
    assert queued.incident.status is Status.EXECUTING and not queued.replayed

    assert remediation.run_pending() == 1
    executed = incidents.incident(incident.id).executions[0]
    assert executed["outcome"] == APPLIED
    assert executed["before"][MAX_CONNECTIONS] == "20" and executed["after"][MAX_CONNECTIONS] == "200"
    assert (executed["requested_by"], executed["approved_by"]) == (SRE, SRE)
    assert "a41f9c2" in executed["evidence"] and len(executed["evidence"]) >= 4  # the change, a metric, a log line, a span
    assert SimulatedCluster(fresh_database).current_value("corrected/A", TARGET, MAX_CONNECTIONS) == "200"


def test_the_same_key_twice_has_one_effect_and_two_records(incidents, remediation, fresh_database):
    incident, roll_back = _approved_rollback(incidents)
    remediation.request_action(incident.id, _request(incident, roll_back))
    remediation.run_pending()

    again = remediation.request_action(incident.id, _request(incident, roll_back))

    assert again.replayed and again.outcome["outcome"] == APPLIED  # the first outcome, though the incident moved on
    assert remediation.run_pending() == 0  # nothing new was queued
    history = incidents.incident(incident.id)
    assert len(history.executions) == 1 and len(history.replays) == 1
    assert [event.event_type for event in history.events].count(h.ACTION_REPLAYED) == 1


def test_a_recent_human_change_is_refused_for_the_machine_and_the_refusal_is_recorded(incidents, remediation):
    incident = planned(incidents, "F")
    roll_back = plan_action(incident, ROLL_BACK)

    with pytest.raises(RecentHumanChange) as refused:
        remediation.request_action(incident.id, _request(incident, roll_back, actor=MACHINE))

    assert "tanvir.ahmed@kolapata.example" in refused.value.message and "22 minutes" in refused.value.message
    after = incidents.incident(incident.id)
    assert after.status is Status.AWAITING_APPROVAL  # the incident keeps its state
    refusal = after.events[-1]
    assert (refusal.event_type, refusal.actor, refusal.data["refusal"]) == (h.ACTION_REFUSED, MACHINE, "RecentHumanChange")


def test_a_held_action_without_a_human_change_needs_approval(incidents, remediation):
    incident = planned(incidents, "A")
    retry = plan_action(incident, RETRY)

    with pytest.raises(ApprovalRequired, match="needs approval"):
        remediation.request_action(incident.id, _request(incident, retry))


def test_a_guard_refusal_cannot_be_run(incidents, remediation):
    incident = planned(incidents, "G")

    with pytest.raises(RefusedByGuard, match="self-heal"):
        remediation.request_action(incident.id, _request(incident, plan_action(incident, ROLL_BACK)))


def test_a_new_action_while_the_first_one_is_verified_is_the_wrong_status(incidents, remediation):
    incident, roll_back = _approved_rollback(incidents)
    retry = plan_action(incident, RETRY)
    incidents.decide_action(incident.id, SRE, "approve", retry["id"], None)
    remediation.request_action(incident.id, _request(incident, roll_back))
    remediation.run_pending()

    with pytest.raises(TransitionNotAllowed, match="VERIFYING"):
        remediation.request_action(incident.id, _request(incident, retry, key="key-2"))
    assert incidents.incident(incident.id).events[-1].event_type == h.ACTION_REFUSED


def test_a_key_used_for_another_action_is_invalid(incidents, remediation):
    incident, roll_back = _approved_rollback(incidents)
    remediation.request_action(incident.id, _request(incident, roll_back))

    with pytest.raises(InvalidInput, match="another action"):
        remediation.request_action(incident.id, _request(incident, plan_action(incident, RETRY)))


@pytest.mark.parametrize("change", [{"plan_id": "INC-001-P9"}, {"action_id": "INC-001-P1-A99"}, {"target": "DestinationRule/kyc-service"}])
def test_unknown_plans_actions_and_targets_are_not_found(incidents, remediation, change):
    incident, roll_back = _approved_rollback(incidents)
    request = _request(incident, roll_back)

    with pytest.raises(NotFound):
        remediation.request_action(incident.id, ActionRequest(**{**request.__dict__, **change}))


def test_a_worker_that_stopped_mid_way_is_replaced_and_the_action_still_runs_once(incidents, remediation, clock, fresh_database):
    incident, roll_back = _approved_rollback(incidents)
    remediation.request_action(incident.id, _request(incident, roll_back))
    SqliteAuditStore(fresh_database).claim_next(clock.now(), 60)  # a worker claims the entry, then dies

    assert remediation.run_pending() == 0  # still claimed by the dead worker
    clock.advance(minutes=2)
    assert remediation.run_pending() == 1
    assert len(incidents.incident(incident.id).executions) == 1


def test_a_value_already_applied_is_not_applied_again():
    cluster = _MemoryCluster({("ds", TARGET, MAX_CONNECTIONS): "200"})
    action = {"title": "roll back", "target": TARGET, "edits": [{"field": MAX_CONNECTIONS, "current_value": "20", "new_value": "200"}]}

    result = ActionCommand("k", "ds", action).run(cluster)

    assert result.outcome == ALREADY_APPLIED and cluster.writes == 0


def test_undo_puts_back_the_values_the_plan_saw():
    cluster = _MemoryCluster({})
    command = ActionCommand("k", "ds", {"title": "roll back", "target": TARGET, "edits": [{"field": MAX_CONNECTIONS, "current_value": "20", "new_value": "200"}]})

    command.run(cluster)
    command.undo(cluster)

    assert cluster.current_value("ds", TARGET, MAX_CONNECTIONS) == "20"


def test_the_outbox_entry_is_written_with_the_status_change_or_not_at_all(fresh_database):
    store = SqliteAuditStore(fresh_database)
    event = HistoryEvent("INC-900", "INC-900", h.STATUS_CHANGED, SRE, "sre_on_call", WALL_START, "late")
    entry = OutboxEntry("key-x", "INC-900", "A1", {}, created_at=WALL_START)

    with pytest.raises(ConcurrentChange):
        store.append([event], expected_count=3, outbox=[entry])  # the history moved on: refused

    assert store.find("key-x") is None


class _MemoryCluster:
    def __init__(self, values):
        self.values = dict(values)
        self.writes = 0

    def current_value(self, dataset_id, target, field):
        return self.values.get((dataset_id, target, field))

    def set_value(self, dataset_id, target, field, value):
        self.writes += 1
        self.values[(dataset_id, target, field)] = value
