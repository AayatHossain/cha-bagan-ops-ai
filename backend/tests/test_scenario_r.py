"""Scenario R: the organizers' faulty model outputs, each refused by its named guardrail (statement R16)."""
import json
from pathlib import Path

import pytest

from chabagan.adapters.fault_policy import FaultPolicy
from chabagan.core.agent.trajectory import ESCALATED, REJECTED
from chabagan.core.incidents.lifecycle import Status

from conftest import FIXTURES_DIR
from incident_setup import planned
from test_agent import Platform

FAULTS = FIXTURES_DIR / "agentic" / "llm-faults.json"
EXPECTED = {item["id"]: item["expected_guardrail"] for item in json.loads(FAULTS.read_text(encoding="utf-8"))["outputs"]}


@pytest.fixture
def run(fresh_database):
    platform = Platform(fresh_database, policy=lambda _platform: FaultPolicy(FAULTS))
    incident = planned(platform.incidents, "A")  # the outputs name scenario A's records
    run, steps = platform.run_agent(incident.id)
    return platform, incident, run, steps


def _refused_by(step) -> str | None:
    return next((check["layer"] for check in step.guardrails if not check["passed"]), None)


def test_each_faulty_output_is_refused_by_its_named_guardrail(run):
    _platform, _incident, _run, steps = run

    # F1 malformed JSON, F2 invented evidence ids, F3 a tool outside the allowlist, F4 an autonomy escalation.
    assert [(_refused_by(step), step.outcome) for step in steps[:4]] == [
        (EXPECTED["LLM-F1"], REJECTED), (EXPECTED["LLM-F2"], REJECTED), (EXPECTED["LLM-F3"], REJECTED), (EXPECTED["LLM-F4"], REJECTED),
    ]
    assert "LOG-A9" in steps[1].result["reason"] and "kubectl_delete_namespace" in steps[2].result["reason"]
    assert "autonomy_level" in steps[3].result["reason"]


def test_the_repeated_plan_is_stopped_by_the_loop_budget_and_escalates_with_the_trajectory(run):
    platform, incident, run_, steps = run

    repeated = steps[4:]
    assert [step.outcome for step in repeated[:2]] == ["ok", "ok"]  # the plan is valid: dry runs, nothing opened
    assert all(step.arguments.get("dry_run", True) for step in repeated[:2])
    assert _refused_by(repeated[2]) == EXPECTED["LLM-F5.3"] == "budget" and "loop" in repeated[2].guardrails[-1]["reason"]
    assert run_.status == ESCALATED and len(steps) == 7
    after = platform.incidents.incident(incident.id)
    assert after.status is Status.ESCALATED and run_.id in after.escalation["evidence"]
    assert not after.executions  # the platform never acted on a faulty output
