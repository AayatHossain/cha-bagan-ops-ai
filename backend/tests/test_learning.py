"""Step 22: calibration, the post-incident review, and corrections reused on later incidents (statement R14)."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chabagan.adapters.api_learning import learning_router
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.attribution.rule_reasoner import RuleReasoner
from chabagan.core.incidents import history as h
from chabagan.core.incidents.cause_review import CauseReview
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.learning.answers import answer_from_record, first_answer, request_row_answers
from chabagan.core.learning.calibration import ABSTAIN, CAUSE, OUTSIDE_MESH, AttributionAnswer, Expectation, calibrate, load_expectations
from chabagan.core.learning.corrections import PREFER, SEND_TO_REVIEW, UNCHANGED, Correction, corrections_from, reconsider, rerank
from chabagan.core.learning.review import write_review
from chabagan.scenario_run import run_scenario
from chabagan.settings import shipped_config

from fakes import FixedClock
from incident_setup import SRE, WALL_START, incident_service, opened, remediation_service

EXPECTATIONS = load_expectations(json.loads((Path(__file__).parent / "acceptance" / "calibration.json").read_text(encoding="utf-8")))
A_CAUSE = dict(object_kind="DestinationRule", object_name="ledger-service", field="trafficPolicy.connectionPool.tcp.maxConnections")


@pytest.fixture
def config():
    return load_slo_config(shipped_config("slo.yaml"))


@pytest.fixture
def incidents(fresh_database, config):
    return incident_service(fresh_database, config, clock=FixedClock(WALL_START))


# ---- calibration ----

def test_the_request_row_engine_is_calibrated_on_a_to_h(fresh_database, config):
    store, evidence = SqliteMetricsStore(fresh_database), SqliteEvidenceStore(fresh_database)
    engine = request_row_answers(store, evidence, evidence, evidence, config, RuleReasoner())

    report = calibrate({key: value for key, value in EXPECTATIONS.items() if key.startswith("corrected/")}, engine)

    assert len(report.scores) == 8 and all(score.correct for score in report.scores)
    assert (report.attribution_precision, report.correct_abstention_rate, report.evidence_path_validity) == (1.0, 1.0, 1.0)


def test_a_dataset_the_engine_cannot_read_is_reported_as_not_measured(fresh_database, config):
    store, evidence = SqliteMetricsStore(fresh_database), SqliteEvidenceStore(fresh_database)
    engine = first_answer(lambda _dataset: None, request_row_answers(store, evidence, evidence, evidence, config, RuleReasoner()))

    report = calibrate({"advanced/P": EXPECTATIONS["advanced/P"], "corrected/A": EXPECTATIONS["corrected/A"]}, engine)

    assert report.not_measured == ("advanced/P",) and [score.dataset_id for score in report.scores] == ["corrected/A"]


def _answer(dataset, change=None, obj=None, fields=(), cited=(("metric", "M1"), ("log", "L1"), ("span", "S1")), known=("M1", "L1", "S1"), dependency=None):
    return AttributionAnswer(dataset, change, obj, tuple(fields), tuple(cited), frozenset(known), dependency)


def test_wrong_answers_lower_each_rate_and_say_why():
    expectations = {
        "x/cause": Expectation(CAUSE, "c1", "DR/a", "f"),
        "x/silent": Expectation(ABSTAIN),
        "x/outside": Expectation(OUTSIDE_MESH, dependency_contains="ledger"),
        "x/blamed": Expectation(ABSTAIN, must_not_blame=("noise1",)),
    }
    answers = {
        "x/cause": _answer("x/cause", "c1", "DR/a", ["f"], cited=(("metric", "M1"), ("log", "GONE"))),
        "x/silent": _answer("x/silent", "c9", "DR/b", ["g"]),
        "x/outside": _answer("x/outside", dependency="ledger-service database pool"),
        "x/blamed": _answer("x/blamed", "noise1", "DR/c"),
    }

    report = calibrate(expectations, answers.get)

    scores = {score.dataset_id: score for score in report.scores}
    assert scores["x/cause"].correct and scores["x/cause"].evidence_valid is False  # LOG id GONE does not exist; no span
    assert not scores["x/silent"].correct and "none is supported" in scores["x/silent"].note
    assert scores["x/outside"].correct and "never names" in scores["x/blamed"].note
    # Three causes named, one right; one of three silent cases stayed silent; two of the three claims cite valid records.
    assert report.attribution_precision == 1 / 3 and report.correct_abstention_rate == 1 / 3
    assert report.evidence_path_validity == 2 / 3


def test_an_incident_finding_record_is_read_as_an_answer(incidents):
    incident = incidents.incident(opened(incidents, "A"))

    answer = answer_from_record(incident.dataset_id, incident.lead_finding, frozenset(incidents.evidence_ids(incident.dataset_id)))

    assert answer.change_event == "a41f9c2" and {kind for kind, _ in answer.cited} >= {"metric", "log", "span"}


# ---- the post-incident review ----

def test_the_review_tells_the_whole_story_from_the_history(incidents, fresh_database):
    record = run_scenario(incidents, remediation_service(incidents, fresh_database), "corrected/A", SRE)
    incident = incidents.incident(record.incident_id)

    review = write_review(incident, "+06:00")

    for heading in ("## Detection", "## Cause", "## Severity and blast radius", "## Plan and the safety gate", "## Actions",
                    "## Verification and closure", "## What went well, and what did not", "## Timeline"):
        assert heading in review
    assert "confirmed by sre-demo (sre_on_call)" in review and "human-change (hold)" in review
    assert "maxConnections: 20 -> 200" in review and "Error budget used: 1.64%" in review
    assert "The first fix recovered the indicator." in review
    assert review.count("\n- 2026-") == len(incident.events) and "(UTC+06:00)" in review


def test_a_review_of_an_incident_still_in_review_says_what_did_not_happen(incidents):
    incident = incidents.incident(opened(incidents, "E"))

    review = write_review(incident)

    assert "No cause named." in review and "No fix was planned." in review and "No action ran." in review


# ---- corrections reused ----

def _correct_a_to_the_older_commit(incidents) -> str:
    """Incident 1: a person replaces the platform's cause (a41f9c2) with the older commit."""
    first = opened(incidents, "A")
    incidents.review_cause(first, CauseReview(actor=SRE, **A_CAUSE, previous_value="100", current_value="200", change_event="7c21e0b",
                                              ruled_out=("a41f9c2: the freeze hotfix was reviewed and approved",),
                                              reason="the month-end raise to 200 exhausts the ledger database"))
    return first


def test_an_earlier_correction_visibly_changes_a_later_decision(incidents):
    first = _correct_a_to_the_older_commit(incidents)
    later = incidents.incident(opened(incidents, "G"))  # same service and failure mode; the finding names a41f9c2 again

    assert later.lead_finding["cause"]["change_event"] == "a41f9c2"
    assert reconsider(later.lead_finding, later.service, [], later.id).outcome == UNCHANGED  # with no lesson: proposed

    declined = [event for event in later.events if event.event_type == h.CAUSE_DECLINED][-1]
    assert later.status is Status.NEEDS_REVIEW and later.cause is None  # with the lesson: a person decides
    assert declined.data["learned_from"] == [first] and declined.data["learned_outcome"] == SEND_TO_REVIEW
    assert first in declined.note and SRE in declined.note and "month-end" in declined.note


def test_a_correction_is_not_applied_to_its_own_incident(incidents):
    first = _correct_a_to_the_older_commit(incidents)
    incident = incidents.incident(first)

    assert reconsider(incident.lead_finding, incident.service, corrections_from([incident]), incident.id).outcome == UNCHANGED


def test_the_change_a_person_chose_before_is_ranked_first():
    lesson = Correction("INC-001", "payments-api", "pool_overflow", "a41f9c2", "7c21e0b", "DestinationRule/ledger-service", SRE,
                        "month-end raise", datetime(2026, 12, 3, tzinfo=timezone.utc))
    finding = {"mode": "pool_overflow", "cause": {"change_event": "aaaa111"}, "candidates": [{"change_event": "7c21e0b"}]}

    chosen = reconsider(finding, "payments-api", [lesson], "INC-002")
    ranked, note = rerank([{"change_event": "d41c9e0"}, {"change_event": "7c21e0b"}], "payments-api", "pool_overflow", [lesson])

    assert chosen.outcome == PREFER and chosen.proposed == "7c21e0b"
    assert [item["change_event"] for item in ranked] == ["7c21e0b", "d41c9e0"] and "INC-001" in note
    assert rerank([{"change_event": "x"}], "kyc-service", "pool_overflow", [lesson]) == ([{"change_event": "x"}], "")


# ---- the routes ----

def test_the_learning_routes_answer(incidents, fresh_database, config):
    _correct_a_to_the_older_commit(incidents)
    later = opened(incidents, "G")
    store, evidence = SqliteMetricsStore(fresh_database), SqliteEvidenceStore(fresh_database)
    engine = request_row_answers(store, evidence, evidence, evidence, config, RuleReasoner())
    app = FastAPI()
    app.include_router(learning_router(incidents, engine, lambda: {"corrected/A": EXPECTATIONS["corrected/A"]}, lambda: "+06:00"))
    client = TestClient(app)

    assert client.get("/api/learning/calibration").json()["attribution_precision"] == 1.0
    assert client.get("/api/learning/corrections").json()[0]["chosen"] == "7c21e0b"
    assert client.get(f"/api/incidents/{later}/learned").json()["outcome"] == SEND_TO_REVIEW
    assert client.get(f"/api/incidents/{later}/review?format=markdown").text.startswith(f"# Post-incident review: {later}")
