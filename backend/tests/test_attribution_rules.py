"""R2 on made-up telemetry: the rules respond to what records say, not to ids or names.

The services, ids, commits and objects here appear in no fixture. Each test
changes one fact and expects the verdict to follow.
"""
import pytest

from chabagan.core.attribution.finding import ATTRIBUTED, NEEDS_REVIEW

from factories import dataset_contents, failing_traffic, log, metric, revision, span
from made_up_incident import CALLER, EDGE, POOL_FIELD, UPSTREAM, attribution_for, made_up_config, overflow_incident


@pytest.fixture
def config(tmp_path):
    return made_up_config(tmp_path)


def findings_for(contents, config):
    return attribution_for(contents, config).findings


def test_renamed_services_ids_and_commit_still_attribute(config):
    (finding,) = findings_for(overflow_incident(), config)

    assert finding.verdict == ATTRIBUTED
    assert (finding.caller, finding.upstream) == (CALLER, UPSTREAM)
    assert finding.cause.change.id == "feed123"
    assert finding.cause.change.object_ref == f"DestinationRule/{UPSTREAM}"
    assert (finding.cause.fields[0].previous_value, finding.cause.fields[0].current_value) == ("300", "30")


def test_the_cause_is_chosen_by_mechanism_not_by_recency(config):
    newer_unrelated = revision("r2", "shop-to-stock", "http[0].retries.attempts", "0", "2", kind="VirtualService", sha="new9999", minutes_before_end=6)
    contents = overflow_incident(config_revisions=[revision("r1", UPSTREAM, POOL_FIELD, "300", "30", sha="feed123"), newer_unrelated])

    (finding,) = findings_for(contents, config)

    # A retry setting cannot overflow a connection pool, however recent it is.
    assert finding.cause.change.id == "feed123"


def test_a_limit_that_was_raised_is_not_a_cause(config):
    contents = overflow_incident(config_revisions=[revision("r1", UPSTREAM, POOL_FIELD, "30", "300")])

    (finding,) = findings_for(contents, config)

    assert finding.verdict == NEEDS_REVIEW
    assert finding.cause is None
    assert "No change in the stored history can produce this failure mode" in finding.review_reason


def test_a_change_on_a_similar_named_service_is_ruled_out(config):
    """The fx-rates trap: 'stock-cache' is not 'stock-svc'."""
    contents = overflow_incident(config_revisions=[revision("r1", "stock-cache", POOL_FIELD, "300", "30", sha="trap000")])

    (finding,) = findings_for(contents, config)

    assert finding.verdict == NEEDS_REVIEW
    assert finding.cause is None
    assert any("trap000" in item.alternative and "stock-cache" in item.reason for item in finding.ruled_out)


def test_two_changes_that_both_fit_go_to_a_reviewer(config):
    contents = overflow_incident(
        config_revisions=[
            revision("r1", UPSTREAM, POOL_FIELD, "300", "30", sha="one1111"),
            revision("r2", f"{UPSTREAM}-pool", "trafficPolicy.connectionPool.http.http1MaxPendingRequests", "1024", "8", sha="two2222"),
        ]
    )

    (finding,) = findings_for(contents, config)

    assert finding.verdict == NEEDS_REVIEW
    assert finding.cause is None
    assert {candidate.change.id for candidate in finding.candidates} == {"one1111", "two2222"}


@pytest.mark.parametrize("dropped, named", [("trace_spans", "trace span"), ("log_lines", "log line")])
def test_missing_evidence_downgrades_the_claim_to_correlated(config, dropped, named):
    (finding,) = findings_for(overflow_incident(**{dropped: []}), config)

    assert finding.verdict == NEEDS_REVIEW
    assert "correlated with commit feed123" in finding.review_reason
    assert any(named in item for item in finding.missing)


def test_no_evidence_of_how_requests_failed_is_reported_as_unknown(config):
    contents = overflow_incident(metric_series=[], log_lines=[], trace_spans=[])

    (finding,) = findings_for(contents, config)

    # The change exists, but nothing links it to the failures: unknown, not a cause.
    assert finding.verdict == NEEDS_REVIEW
    assert finding.mode is None and finding.cause is None


def test_rephrasing_the_fault_changes_the_analysis(config):
    """The same records with the proxy reporting 'no healthy upstream' are a different failure."""
    contents = overflow_incident(
        metric_series=[metric("m9", "kube_deployment_status_replicas_ready", 0, deployment=UPSTREAM)],
        log_lines=[log("l9", CALLER, '{"msg":"no healthy upstream","upstream":"stock-svc"}')],
        trace_spans=[span("s9", CALLER, "CLIENT", {"http.response.status_code": 503, "server.address": UPSTREAM, "response_flags": "UH"})],
    )

    (finding,) = findings_for(contents, config)

    assert finding.mode.id == "no_healthy_upstream"
    # A lowered pool limit does not make hosts unhealthy, so it is not blamed.
    assert finding.verdict == NEEDS_REVIEW


def test_a_log_without_a_flag_is_read_from_its_text(config):
    contents = overflow_incident(log_lines=[log("l1", CALLER, '{"msg":"reset reason: overflow","upstream":"stock-svc"}')])

    (finding,) = findings_for(contents, config)

    assert finding.verdict == ATTRIBUTED
    assert any(item.kind == "log" for item in finding.evidence)


def test_a_healthy_service_with_no_failure_signal_has_no_findings(config):
    contents = dataset_contents(failing_traffic(CALLER, failed=1)[1:], [CALLER, UPSTREAM, EDGE])

    assert findings_for(contents, config) == ()
