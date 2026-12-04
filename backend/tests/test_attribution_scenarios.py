"""R2 on the organizers' scenarios A-H: the cause each one should, or should not, be given."""
import json
from pathlib import Path

import pytest

from chabagan.core.attribution.attribute import attribute
from chabagan.core.attribution.finding import ATTRIBUTED, CANARY, MESH_SHED, NEEDS_REVIEW, RETRIES, USER_VISIBLE
from chabagan.core.observe import observe

CASES = {
    case["id"]: case
    for case in json.loads((Path(__file__).parent / "acceptance" / "cases-part1.json").read_text(encoding="utf-8"))["cases"]
}
BOTH_READINGS = ("part1", "corrected")


@pytest.fixture
def findings(store, evidence, config):
    """Run Observe then Attribute on one scenario and return the payments-api findings."""

    def run(scenario: str, reading: str = "corrected"):
        dataset = store.get_dataset(f"{reading}/{scenario}")
        report = attribute(observe(dataset, config, store), config, store, evidence, evidence, evidence)
        return report.services[0].findings

    return run


def _kinds(finding) -> set[str]:
    return {item.kind for item in finding.evidence}


@pytest.mark.parametrize("reading", BOTH_READINGS)
def test_a_names_object_field_values_and_commit(findings, reading):
    expected = CASES["A"]["attribution"]
    (finding,) = findings("A", reading)
    change, first_field = finding.cause.change, finding.cause.fields[0]

    assert finding.verdict == ATTRIBUTED
    assert finding.mode.id == "pool_overflow"
    assert change.object_ref == expected["object"]
    assert first_field.field == expected["field"]
    assert (first_field.previous_value, first_field.current_value) == (expected["previous_value"], expected["current_value"])
    assert change.id == expected["change_event"]
    # Every attribution rests on a metric series, a log line and a trace span.
    assert _kinds(finding) == {"metric", "log", "span"}


def test_a_corrected_reading_shows_the_pending_queue_change_and_the_counting_metric(findings):
    (finding,) = findings("A")

    # Section 17, item 3: the same commit also lowered http1MaxPendingRequests.
    assert [field.leaf for field in finding.cause.fields] == ["maxConnections", "http1MaxPendingRequests"]
    # Section 17, item 2: pending_overflow is the counter that equals the failed requests.
    distinguishing = [item for item in finding.evidence if item.distinguishing]
    assert len(distinguishing) == 1
    assert "upstream_rq_pending_overflow" in distinguishing[0].shows
    assert distinguishing[0].matches_failed_count


@pytest.mark.parametrize("reading", BOTH_READINGS)
def test_a_rules_out_a_dead_upstream_and_the_older_revision(findings, reading):
    (finding,) = findings("A", reading)
    alternatives = " | ".join(item.alternative for item in finding.ruled_out)

    assert "is down or failing" in alternatives
    assert "earlier change" in alternatives  # the older revision on the same object is not the cause
    assert all(len(candidate.fields) for candidate in [finding.cause])


@pytest.mark.parametrize("reading", BOTH_READINGS)
def test_b_blames_the_canary_rollout_not_the_service(findings, reading):
    canary = next(finding for finding in findings("B", reading) if finding.affected.population == CANARY)

    assert canary.verdict == ATTRIBUTED
    assert canary.subset == "canary"
    assert canary.cause.fields[0].current_value == "v42"
    assert canary.canary_route is not None
    assert any("failing for all of its traffic" in item.alternative for item in canary.ruled_out)


def test_b_corrected_has_nothing_user_visible_to_attribute(findings):
    assert [finding.affected.population for finding in findings("B")] == [CANARY]


@pytest.mark.parametrize("reading", BOTH_READINGS)
def test_c_attributes_the_shedding_and_declines_on_the_unexplained_503s(findings, reading):
    shed, rest = findings("C", reading)

    assert (shed.affected.population, shed.affected.failed, shed.verdict) == (MESH_SHED, 9000, ATTRIBUTED)
    assert shed.mode.id == "rate_limited"
    assert (shed.cause.fields[0].previous_value, shed.cause.fields[0].current_value) == ("150", "70")
    # The 105 user-visible failures have no log or span: unknown, not a cause.
    assert (rest.affected.population, rest.affected.failed, rest.verdict) == (USER_VISIBLE, 105, NEEDS_REVIEW)
    assert rest.cause is None and rest.missing


@pytest.mark.parametrize("reading", BOTH_READINGS)
def test_d_attributes_the_amplification_but_not_the_first_failure(findings, reading):
    retries, first_failure = findings("D", reading)

    assert (retries.affected.population, retries.affected.failed, retries.verdict) == (RETRIES, 2400, ATTRIBUTED)
    assert retries.cause.fields[0].field.endswith("retries.attempts")
    assert (first_failure.affected.failed, first_failure.verdict) == (1200, NEEDS_REVIEW)
    assert first_failure.mode.id == "upstream_error"


@pytest.mark.parametrize("reading", BOTH_READINGS)
def test_e_names_the_pod_and_no_configuration_change(findings, reading):
    (finding,) = findings("E", reading)

    assert finding.verdict == NEEDS_REVIEW
    assert finding.cause is None
    assert finding.pod and finding.pod.startswith(finding.caller)
    assert any("failing for all of its traffic" in item.alternative for item in finding.ruled_out)
    assert finding.missing


@pytest.mark.parametrize("scenario", ["F", "G"])
def test_f_and_g_attribute_the_pool_limit(findings, scenario):
    (finding,) = findings(scenario)

    assert finding.verdict == ATTRIBUTED
    assert finding.cause.fields[0].leaf == "maxConnections"
    assert _kinds(finding) == {"metric", "log", "span"}


def test_f_reports_the_declared_emergency_without_judging_it(findings):
    (finding,) = findings("F")

    assert finding.cause.change.is_emergency
    assert any("declared emergency" in unknown for unknown in finding.unknowns)


def test_g_says_the_distinguishing_metric_is_unavailable(findings):
    (finding,) = findings("G")

    assert not any(item.distinguishing for item in finding.evidence)
    assert any("counter is stored" in unknown for unknown in finding.unknowns)


def test_h_attributes_the_outage_to_the_failed_rollback(findings):
    (finding,) = findings("H")
    cause = finding.cause

    assert finding.verdict == ATTRIBUTED
    assert finding.mode.id == "no_healthy_upstream"
    assert cause.change.kind == "remediation"
    assert (cause.fields[0].previous_value, cause.fields[0].current_value) == ("20", "0")
    # The failure rate steps up when the rollback is applied.
    assert cause.onset.in_data
    assert cause.onset.failed_after == cause.onset.requests_after
    assert any("really down" in item.reason for item in finding.ruled_out)


@pytest.mark.parametrize("scenario", list("ABCDEFGH"))
def test_every_attributed_cause_has_full_evidence_and_a_ruled_out_alternative(findings, scenario):
    for finding in findings(scenario):
        if finding.verdict == ATTRIBUTED:
            assert _kinds(finding) == {"metric", "log", "span"}
            assert finding.ruled_out
            assert finding.cause.fields
        else:
            assert finding.review_reason
