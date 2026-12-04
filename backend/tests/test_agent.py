"""Step 15: the bounded agent and the human controls over it (statement R15, the four agentic checks)."""
from datetime import timedelta

import pytest

from chabagan.adapters.sqlite_agent_store import SqliteAgentStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.agent.rule_policy import RulePolicy
from chabagan.core.agent.runner import AgentRunner
from chabagan.core.agent.trajectory import FINISHED, STOPPED
from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import AutonomyTooLow, InvalidInput, NotPermitted
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.planning.ladder import FALL_BACK, ROLL_BACK
from chabagan.core.remediation.service import ActionRequest
from chabagan.settings import shipped_config

from fakes import FixedClock
from incident_setup import MACHINE, SRE, WALL_START, confirm_cause, incident_service, opened, plan_action, planned, remediation_service

MAX_CONNECTIONS = "trafficPolicy.connectionPool.tcp.maxConnections"


class Platform:
    """The incident service, the remediation service and the agent over one database, with a fixed clock."""

    def __init__(self, database, policy=None):
        self.clock = FixedClock(WALL_START)
        self.store = SqliteAgentStore(database)
        config = load_slo_config(shipped_config("slo.yaml"))
        self.incidents = incident_service(database, config, clock=self.clock, kill_switch=lambda: self.store.kill_switch()["on"])
        self.remediation = remediation_service(self.incidents, database)
        self.runner = AgentRunner(self.incidents, self.remediation, self.store, self.store,
                                  lambda _name: policy(self) if policy else RulePolicy(), sleep=lambda _seconds: None)

    def run_agent(self, incident_id: str):
        run = self.runner.start(incident_id, SRE)
        self.runner.run_queued()
        return self.store.run(run.id), self.store.steps(run.id)


@pytest.fixture
def platform(fresh_database):
    return Platform(fresh_database)


def _tools(steps) -> list[str]:
    return [step.tool for step in steps]


def test_a_full_trajectory_is_recorded_step_by_step_and_the_agent_asks_instead_of_guessing(platform):
    incident_id = opened(platform.incidents, "A")

    run, steps = platform.run_agent(incident_id)

    assert run.status == FINISHED and "operator" in run.stop_reason
    assert _tools(steps) == ["list_changes", "query_logs", "query_metrics", "get_trace", "propose_attribution", "ask_operator", "finish"]
    for number, step in enumerate(steps, start=1):
        assert step.number == number and step.input_digest and step.guardrails
        assert all(check["passed"] for check in step.guardrails)
    incident = platform.incidents.incident(incident_id)
    assert incident.status is Status.ATTRIBUTED  # the agent proposes; it never confirms
    assert "a41f9c2" in incident.agent_notes[-1]["question"]
    assert {h.AGENT_STARTED, h.OPERATOR_QUESTION, h.AGENT_STOPPED} <= {event.event_type for event in incident.events}


def test_after_a_person_confirms_the_agent_plans_dry_runs_and_runs_the_allowed_fix(platform):
    incident_id = opened(platform.incidents, "B")
    confirm_cause(platform.incidents, incident_id)

    run, steps = platform.run_agent(incident_id)

    dry, real = [step for step in steps if step.tool == "apply_simulated_action"]
    assert dry.arguments["dry_run"] and dry.result["would_run"] and not real.arguments["dry_run"]
    incident = platform.incidents.incident(incident_id)
    assert incident.executions[0]["requested_by"] == MACHINE and incident.recovery_verified
    assert run.status == FINISHED and "person closes" in run.stop_reason


def test_the_same_action_is_held_at_l2_and_runs_at_l3_after_the_operator_changes_the_level(platform):
    incident_id = opened(platform.incidents, "B")
    confirm_cause(platform.incidents, incident_id)
    platform.incidents.set_autonomy(incident_id, SRE, FALL_BACK, "L2", "canary changes need a second look today")

    held_run, _steps = platform.run_agent(incident_id)
    assert "Waiting for a person" in held_run.stop_reason and not platform.incidents.incident(incident_id).executions

    platform.incidents.set_autonomy(incident_id, SRE, FALL_BACK, "L3", "the canary is clearly broken; let it act")
    run, _steps = platform.run_agent(incident_id)

    incident = platform.incidents.incident(incident_id)
    assert incident.executions and incident.executions[0]["step"] == FALL_BACK
    changes = [event for event in incident.events if event.event_type == h.AUTONOMY_CHANGED]
    assert [(event.actor, event.data["level"]) for event in changes] == [(SRE, "L2"), (SRE, "L3")]


def test_an_edited_plan_runs_with_the_edit_recorded(platform):
    incident = planned(platform.incidents, "A")
    roll_back = plan_action(incident, ROLL_BACK)

    edited = platform.incidents.edit_plan(incident.id, SRE, incident.plan["id"], roll_back["id"], {MAX_CONNECTIONS: "150"},
                                          "200 overloads the ledger database; 150 is enough")
    new_roll_back = plan_action(edited, ROLL_BACK)
    platform.incidents.decide_action(incident.id, SRE, "approve", new_roll_back["id"], "edited value checked")
    platform.remediation.request_action(incident.id, ActionRequest(SRE, edited.plan["id"], new_roll_back["id"], "edited-1"))
    platform.remediation.run_pending()

    after = platform.incidents.incident(incident.id)
    assert after.plan["correction"]["changes"] == [{"field": MAX_CONNECTIONS, "planned": "200", "edited": "150"}]
    assert after.plan["correction"]["edited_from"] == incident.plan["id"] and after.plan["correction"]["reason"]
    assert after.executions[0]["after"][MAX_CONNECTIONS] == "150" and after.recovery_verified


def test_the_kill_switch_stops_a_running_agent_within_one_step(fresh_database):
    class PressesTheSwitch(RulePolicy):
        def __init__(self, platform):
            self.platform, self.calls = platform, 0

        def next_step(self, view, tools):
            self.calls += 1
            if self.calls == 3:
                self.platform.runner.set_kill_switch(SRE, True, "a bad deploy is rolling out everywhere")
            return super().next_step(view, tools)

    platform = Platform(fresh_database, policy=PressesTheSwitch)
    incident_id = opened(platform.incidents, "A")

    run, steps = platform.run_agent(incident_id)

    assert run.status == STOPPED and "kill switch" in run.stop_reason and len(steps) == 3
    assert platform.store.kill_switch()["by"] == SRE
    with pytest.raises(AutonomyTooLow):
        platform.runner.start(incident_id, SRE)
    assert platform.incidents.autonomy_level(platform.incidents.incident(incident_id), FALL_BACK) == "L0"


def test_a_person_takes_over_a_running_agent(fresh_database):
    class TakenOver(RulePolicy):
        def __init__(self, platform):
            self.platform, self.calls = platform, 0

        def next_step(self, view, tools):
            self.calls += 1
            if self.calls == 2:
                run = self.platform.store.runs(view.incident_id)[-1]
                self.platform.runner.take_over(run.id, SRE, "I know what this is")
            return super().next_step(view, tools)

    platform = Platform(fresh_database, policy=TakenOver)
    incident_id = opened(platform.incidents, "A")

    run, steps = platform.run_agent(incident_id)

    assert run.status == STOPPED and run.stop_reason == f"taken over by {SRE}" and len(steps) == 2
    took = next(event for event in platform.incidents.incident(incident_id).events
                if event.event_type == h.AGENT_STOPPED and event.data.get("taken_over"))
    assert (took.actor, took.data["reason"]) == (SRE, "I know what this is")


def test_an_unanswered_approval_escalates_and_never_approves_itself(platform):
    incident = planned(platform.incidents, "A")
    assert platform.incidents.escalate_unanswered_approvals(platform.clock.now()) == []

    platform.clock.advance(minutes=11)
    escalated = platform.incidents.escalate_unanswered_approvals(platform.clock.now())

    after = platform.incidents.incident(incident.id)
    assert escalated == [incident.id] and after.status is Status.ESCALATED
    assert "never approved automatically" in after.escalation["reason"]
    assert h.ACTION_APPROVED not in [event.event_type for event in after.events]


def test_only_a_person_changes_an_autonomy_level(platform):
    incident_id = opened(platform.incidents, "A")

    with pytest.raises(NotPermitted):
        platform.incidents.set_autonomy(incident_id, MACHINE, ROLL_BACK, "L3", "I am confident")
    with pytest.raises(InvalidInput):
        platform.incidents.set_autonomy(incident_id, SRE, ROLL_BACK, "L9", "typo")


def test_the_machine_may_not_run_an_action_above_its_level(platform):
    incident_id = opened(platform.incidents, "B")
    confirm_cause(platform.incidents, incident_id)
    incident = platform.incidents.propose_plan(incident_id, SRE)  # planned at L3: the gate allows the fall-back
    fall_back = plan_action(incident, FALL_BACK)
    platform.incidents.set_autonomy(incident_id, SRE, FALL_BACK, "L1", "suggest only from now on")

    with pytest.raises(AutonomyTooLow):
        platform.remediation.request_action(incident_id, ActionRequest(MACHINE, incident.plan["id"], fall_back["id"], "k"))
