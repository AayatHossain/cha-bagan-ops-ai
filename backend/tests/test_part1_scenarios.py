"""Step 14: scenarios A to H from replay to the end, checked against the organizers' expected behaviour.

Each scenario runs the whole chain the way an operator would (chabagan.scenario_run),
on the shipped data and on a renamed copy, and the checks follow
acceptance/cases-part1.json "expected_behaviour" (corrected reading).
"""
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

from chabagan.adapters.fixtures import available_scenarios, read_scenario
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.incidents import history as h
from chabagan.core.incidents.incident import Incident
from chabagan.core.incidents.lifecycle import Status
from chabagan.scenario_run import ScenarioRecord, run_scenario
from chabagan.settings import shipped_config

from conftest import FIXTURES_DIR
from fakes import FixedClock
from incident_setup import SRE, WALL_START, incident_service, remediation_service
from renamed_fixtures import SERVICES, rename, renamed_fixtures

CASES = json.loads((Path(__file__).parent / "acceptance" / "cases-part1.json").read_text(encoding="utf-8"))["cases"]
CASE = {case["id"]: case for case in CASES}


@dataclass
class Runs:
    records: dict[str, ScenarioRecord]
    incidents: dict[str, Incident]
    named: Callable[[str], str]  # the shipped name as it appears in this data set
    service: object  # the incident service, to read stored telemetry


@pytest.fixture(scope="module", params=["shipped", "renamed"])
def runs(request, tmp_path_factory) -> Runs:
    folder = tmp_path_factory.mktemp(request.param)
    if request.param == "shipped":
        source, mapping = FIXTURES_DIR, {}
    else:
        source, mapping = folder / "fixtures", None
        mapping = renamed_fixtures(FIXTURES_DIR, source)
    named = (lambda value: rename(value, mapping)) if mapping else (lambda value: value)

    database = folder / "platform.db"
    store, evidence = SqliteMetricsStore(database), SqliteEvidenceStore(database)
    for scenario in available_scenarios(source, "corrected"):
        contents = read_scenario(source, "corrected", scenario)
        store.replace_dataset(contents)
        evidence.replace_evidence(contents)
    config_path = folder / "slo.yaml"
    config_path.write_text(rename(shipped_config("slo.yaml").read_text(encoding="utf-8"), SERVICES) if mapping else
                           shipped_config("slo.yaml").read_text(encoding="utf-8"), encoding="utf-8")

    incidents = incident_service(database, load_slo_config(config_path), clock=FixedClock(WALL_START))
    remediation = remediation_service(incidents, database)
    records = {scenario: run_scenario(incidents, remediation, f"corrected/{scenario}", SRE) for scenario in "ABCDEFGH"}
    return Runs(records, {key: incidents.incident(record.incident_id) for key, record in records.items()}, named, incidents)


def _types(incident: Incident) -> list[str]:
    return [event.event_type for event in incident.events]


def _evidence_kinds(incident: Incident) -> set[str]:
    return {item["kind"] for item in incident.lead_finding["evidence"]}


def test_a_attributes_the_commit_fixes_it_and_closes_with_the_budget_used(runs):
    record, incident = runs.records["A"], runs.incidents["A"]
    expected = CASE["A"]["attribution"]

    assert record.notify == "page" and record.severity == "SEV-1"
    assert incident.indicator["exclusions"] and incident.indicator["fired_tiers"]  # exclusions applied, two windows
    assert record.cause["object"] == runs.named(expected["object"]) and record.cause["change_event"] == runs.named(expected["change_event"])
    fields = {field["field"]: (field["previous_value"], field["current_value"]) for field in record.cause["fields"]}
    assert fields[expected["field"]] == (expected["previous_value"], expected["current_value"])
    assert "trafficPolicy.connectionPool.http.http1MaxPendingRequests" in fields  # corrected: the same commit
    assert {"metric", "log", "span"} <= _evidence_kinds(incident)
    assert any("upstream_rq_pending_overflow" in item["shows"] for item in incident.lead_finding["evidence"])
    roll_back = next(item for item in record.plan if item["step"] == "roll_back")
    assert "human-change" in roll_back["stopped_by"]  # held for the human change 10 minutes before
    assert record.execution["outcome"] == "applied" and record.verification["recovered"]
    assert record.final_status == Status.RESOLVED.value and record.budget_used["failed_requests"] == 4260


def test_b_blames_the_canary_route_not_the_service_and_does_not_page(runs):
    record, incident = runs.records["B"], runs.incidents["B"]

    assert record.notify == "ticket" and incident.indicator["error_rate"] < 0.001
    assert not [tier for tier in incident.indicator["fired_tiers"] if tier["action"] == "page"]
    assert incident.lead_finding["population"] == "canary" and incident.lead_finding["canary_route"]
    assert record.cause["object"] != f"DestinationRule/{runs.named('ledger-service')}"
    assert record.final_status == Status.RESOLVED.value and record.verification["healed"] == "canary"


def test_c_counts_the_shed_requests_by_rule_and_shows_the_user_visible_rate(runs):
    incident = runs.incidents["C"]

    removed = {item["rule"]: item["removed"] for item in incident.indicator["exclusions"]}
    assert removed["mesh-local-rate-limit"] == 9000
    assert 0 < incident.indicator["error_rate"] < 0.01  # shown separately from the 30% shed
    assert runs.records["C"].final_status == Status.NEEDS_REVIEW.value


def test_d_shows_the_retry_counters_and_charges_the_user_visible_rate(runs):
    incident = runs.incidents["D"]
    amplification = incident.amplification

    assert (amplification["attempts"], amplification["retries"]) == (32400, 2400) and amplification["counter_series"]
    assert amplification["attempts_per_failed_request"] == 3 and amplification["load_amplification"] == pytest.approx(1.08, abs=0.005)
    assert incident.indicator["error_rate"] == pytest.approx(0.04)


def test_e_raises_sev2_with_the_pod_named_and_no_cause_on_the_service(runs):
    record, incident = runs.records["E"], runs.incidents["E"]

    assert not incident.indicator["fired_tiers"] and record.notify == "ticket"
    assert record.severity == "SEV-2" and incident.blast_radius["scope"] == "pod"
    assert runs.named("payments-api") in incident.blast_radius["scope_name"]
    assert record.cause is None and record.final_status == Status.NEEDS_REVIEW.value


def test_f_holds_the_rollback_naming_the_person_the_age_and_the_reason(runs):
    record, incident = runs.records["F"], runs.incidents["F"]
    roll_back = next(item for item in record.plan if item["step"] == "roll_back")

    assert {"human-change", "emergency-change"} <= set(roll_back["stopped_by"])
    held = next(event for event in incident.events if event.event_type == h.APPROVAL_REQUESTED and "roll back" in event.note.lower())
    assert "tanvir.ahmed@" in held.note and "22 minutes" in held.note and "EMERGENCY-1142" in held.note
    types = _types(incident)
    assert types.index(h.ACTION_APPROVED) < types.index(h.ACTION_EXECUTED)  # never run before a person approved it


def test_g_refuses_to_fight_the_controller_and_escalates_with_the_contention(runs):
    record, incident = runs.records["G"], runs.incidents["G"]
    roll_back = next(item for item in record.plan if item["step"] == "roll_back")
    target = incident.cause["object"]
    writers = [line for line in runs.service.telemetry.logs.log_lines(incident.dataset_id) if target in map(str, line.fields.values())]

    assert roll_back["outcome"] == "refused" and roll_back["stopped_by"] == ["self-heal-controller"]
    assert record.final_status == Status.ESCALATED.value and h.ACTION_EXECUTED not in _types(incident)
    assert len({line.service for line in writers}) == 2  # the GitOps controller and the platform
    assert {line.id for line in writers} <= set(incident.escalation["evidence"])


def test_h_escalates_with_the_evidence_and_never_retries_the_failed_fix(runs):
    record, incident = runs.records["H"], runs.incidents["H"]

    assert "roll_back" not in [item["step"] for item in record.plan]
    assert record.final_status == Status.ESCALATED.value and incident.escalation["evidence"]
    assert h.ACTION_EXECUTED not in _types(incident)
    assert runs.service.history(incident.id)  # the platform's own history stays readable


def test_every_named_cause_links_a_metric_a_log_line_and_a_span(runs):
    named = [incident for incident in runs.incidents.values() if incident.cause]

    assert len(named) == 5  # A, B, F, G, H
    for incident in named:
        assert {"metric", "log", "span"} <= _evidence_kinds(incident), incident.dataset_id
        assert incident.lead_finding["ruled_out"], incident.dataset_id
