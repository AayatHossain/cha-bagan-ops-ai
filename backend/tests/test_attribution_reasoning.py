"""R2 with a reasoner in the loop: the model proposes, the rules decide.

A scripted reasoner plays the model. Each test gives it one kind of answer
(right, invented, contradicting, silent, unavailable) and expects the checks
to keep anything unproven out of an attributed cause.
"""
import dataclasses

import pytest

from chabagan.core.attribution.attribute import NOT_NEEDED
from chabagan.core.attribution.finding import ATTRIBUTED, NEEDS_REVIEW
from chabagan.core.attribution.reasoning import (
    UNKNOWN_MODE,
    Citation,
    Intent,
    Proposal,
    ProposedCause,
    ProposedField,
)

from factories import dataset_contents, failing_traffic, log, metric, span
from fakes import ScriptedReasoner
from made_up_incident import (
    CALLER,
    CLUSTER,
    COMMIT,
    EDGE,
    POOL_FIELD,
    SIBLING,
    UPSTREAM,
    attribution_for,
    made_up_config,
    overflow_incident,
)

POOL_CHANGE = ProposedCause("DestinationRule", UPSTREAM, COMMIT, (ProposedField(POOL_FIELD, "300", "30"),))


@pytest.fixture
def config(tmp_path):
    return made_up_config(tmp_path)


def proposal(**overrides) -> Proposal:
    """What a correct model answers for the overflow incident."""
    correct = Proposal(
        failure_mode="pool_overflow",
        caller=CALLER,
        upstream=UPSTREAM,
        subset=None,
        pod=None,
        verdict=ATTRIBUTED,
        cause=POOL_CHANGE,
        citations=(Citation("m1", "the pending queue overflowed"), Citation("l1", "overflow"), Citation("s1", "rejected")),
        narrative="The sidecar of shop-api turned the calls away after the pool limit was lowered.",
        intent=Intent("unclear", "the message does not say why"),
    )
    return dataclasses.replace(correct, **overrides)


def findings_with(model_answer: Proposal, config, contents=None):
    return attribution_for(contents or overflow_incident(), config, ScriptedReasoner(model_answer)).findings


def failed_checks(finding) -> str:
    return " | ".join(check.detail for check in finding.checks if not check.passed)


def test_a_proposal_that_passes_every_check_is_attributed(config):
    (finding,) = findings_with(proposal(), config)

    assert finding.verdict == ATTRIBUTED
    assert finding.cause.change.id == COMMIT
    assert all(check.passed for check in finding.checks)
    # The model's own account is kept beside the checked result.
    assert finding.proposal.narrative.startswith("The sidecar")
    assert any(item.cited_as == "overflow" for item in finding.evidence)


def test_an_invented_evidence_id_is_refused(config):
    cited = (*proposal().citations, Citation("LOG-Z9", "a log that does not exist"))

    (finding,) = findings_with(proposal(citations=cited), config)

    assert finding.verdict == NEEDS_REVIEW
    assert "LOG-Z9" in failed_checks(finding)
    assert all(item.record_id != "LOG-Z9" for item in finding.evidence)


def test_a_change_that_is_not_in_the_history_is_refused(config):
    invented = dataclasses.replace(POOL_CHANGE, change_event="dead999")

    (finding,) = findings_with(proposal(cause=invented), config)

    assert finding.verdict == NEEDS_REVIEW
    assert "no change event 'dead999' is stored" in finding.review_reason


def test_wrong_values_for_a_real_change_are_refused(config):
    wrong = dataclasses.replace(POOL_CHANGE, fields=(ProposedField(POOL_FIELD, "500", "30"),))

    (finding,) = findings_with(proposal(cause=wrong), config)

    assert finding.verdict == NEEDS_REVIEW
    assert f"{COMMIT} does not hold" in failed_checks(finding)


def test_a_reading_against_the_proxys_own_flag_is_refused(config):
    """The records carry the overflow flag; a model that calls it 'no healthy upstream' is not believed."""
    findings = findings_with(proposal(failure_mode="no_healthy_upstream"), config)

    assert all(finding.verdict == NEEDS_REVIEW for finding in findings)
    misread = next(finding for finding in findings if finding.mode.id == "no_healthy_upstream")
    assert "Connection pool overflow" in failed_checks(misread)


def test_a_model_that_declines_keeps_the_finding_in_review(config):
    (finding,) = findings_with(proposal(verdict=NEEDS_REVIEW, cause=None), config)

    # The rules could tie the change to the failure, but the two do not agree, so a human decides.
    assert finding.verdict == NEEDS_REVIEW
    assert "declined" in finding.review_reason
    assert finding.cause.change.id == COMMIT


def test_a_failure_the_model_did_not_report_is_still_shown(config):
    (finding,) = attribution_for(overflow_incident(), config, ScriptedReasoner()).findings

    assert finding.mode.id == "pool_overflow"
    assert finding.verdict == NEEDS_REVIEW
    assert "does not mention it" in failed_checks(finding)


def test_a_service_outside_the_directory_is_never_accepted(config):
    findings = findings_with(proposal(upstream="ghost-svc"), config)

    assert all(finding.verdict == NEEDS_REVIEW for finding in findings)
    assert any("'ghost-svc' is not in the service directory" in failed_checks(finding) for finding in findings)


def test_a_similar_named_service_that_no_record_mentions_is_refused(config):
    findings = findings_with(proposal(upstream=SIBLING), config)

    assert all(finding.verdict == NEEDS_REVIEW for finding in findings)
    assert any(f"no cited record mentions {SIBLING}" in failed_checks(finding) for finding in findings)


def test_a_service_name_given_as_a_pod_is_refused(config):
    (finding,) = findings_with(proposal(pod=EDGE), config)

    assert finding.verdict == NEEDS_REVIEW
    assert f"no cited record names a pod '{EDGE}'" in failed_checks(finding)


def test_when_the_model_is_unavailable_the_rules_answer_and_a_reviewer_confirms(config):
    result = attribution_for(overflow_incident(), config, ScriptedReasoner(unavailable="the model did not answer"))

    (finding,) = result.findings
    assert result.reasoning_failure == "the model did not answer"
    assert result.reasoning.reasoner == "rules"
    # The observations and the rule-checked cause stay; the verdict waits for a human.
    assert finding.cause.change.id == COMMIT
    assert finding.verdict == NEEDS_REVIEW
    assert "the model did not answer" in finding.review_reason


def reworded_incident():
    """The same overflow, but with no response flag, no known counter and unfamiliar wording."""
    return overflow_incident(
        metric_series=[
            metric("m7", "sidecar_requests_turned_away_total", 100, cluster=CLUSTER, workload=CALLER),
            metric("m2", "kube_deployment_status_replicas_ready", 4, deployment=UPSTREAM),
        ],
        log_lines=[log("l7", CALLER, "stock-svc: local queue is full, the call was dropped before it left the sidecar")],
        trace_spans=[
            span("s7", CALLER, "CLIENT", {"http.response.status_code": 503, "server.address": UPSTREAM}),
            span("s2", UPSTREAM, "SERVER", {"http.response.status_code": 200}, trace="trace-2", failed=False),
        ],
    )


def test_the_rules_alone_cannot_read_a_reworded_log(config):
    (finding,) = attribution_for(reworded_incident(), config).findings

    assert finding.mode is None and finding.verdict == NEEDS_REVIEW


def test_the_model_reads_a_reworded_log_and_the_rules_confirm_the_change(config):
    """The step only a model can do: match unfamiliar wording to a failure mode."""
    cited = (Citation("m7", "calls turned away"), Citation("l7", "the queue was full"), Citation("s7", "503 before leaving"))

    (finding,) = findings_with(proposal(citations=cited), config, reworded_incident())

    assert finding.verdict == ATTRIBUTED
    assert finding.cause.change.id == COMMIT
    wording = next(check for check in finding.checks if "proxy" in check.name)
    assert wording.passed and "rests on the wording" in wording.detail


def test_failures_the_model_cannot_name_are_shown_with_the_unexplained_ones(config):
    contents = overflow_incident(
        metric_series=[metric("m5", "http_requests_errors_total", 100, service=CALLER)], log_lines=[], trace_spans=[]
    )
    unnamed = proposal(failure_mode=UNKNOWN_MODE, upstream=None, verdict=NEEDS_REVIEW, cause=None, citations=(Citation("m5", "errors"),))

    (finding,) = findings_with(unnamed, config, contents)

    assert finding.mode is None and finding.verdict == NEEDS_REVIEW
    assert finding.affected.failed == 100
    assert finding.proposal is unnamed


def test_a_healthy_service_is_not_sent_to_the_model(config):
    reasoner = ScriptedReasoner(proposal())
    contents = dataset_contents(failing_traffic(CALLER, failed=1)[1:], [CALLER, UPSTREAM, EDGE])

    result = attribution_for(contents, config, reasoner)

    assert result.findings == () and reasoner.packets == []
    assert result.reasoning.reasoner == NOT_NEEDED


def test_the_model_is_given_the_records_but_not_the_rules_answer(config):
    reasoner = ScriptedReasoner(proposal())

    attribution_for(overflow_incident(), config, reasoner)

    (packet,) = reasoner.packets
    assert {line.id for line in packet.logs} == {"l1"} and packet.traffic.failed_requests == 100
    # A packet holds stored records and counts only: no failure mode, no chosen change.
    assert {field.name for field in dataclasses.fields(packet)} == {
        "service", "measured_at", "evaluated_at", "traffic", "services", "metrics", "logs", "spans", "changes", "canary_routes",
    }
