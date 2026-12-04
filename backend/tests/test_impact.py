"""Step 10: blast radius, internal against user-visible error rate, and severity (statement R3 and Section 3)."""
import pytest

from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.impact.blast_radius import POD
from chabagan.core.impact.dependencies import dependency_graph
from chabagan.core.impact.severity import SEV_1, SEV_2, UNATTRIBUTED, decide_severity
from chabagan.core.incidents import history as h
from chabagan.core.incidents.cause_review import CauseReview
from chabagan.core.incidents.errors import InvalidInput, NotPermitted
from chabagan.core.model import TraceSpan
from chabagan.settings import shipped_config

from incident_setup import MANAGER, OWNER, SRE, incident_service, opened


@pytest.fixture
def shipped():
    """The shipped ladder: tiers 3 and 4 raise a ticket (Section 17, item 11), so C does not page."""
    return load_slo_config(shipped_config("slo.yaml"))


@pytest.fixture
def service(fresh_database, shipped):
    return incident_service(fresh_database, shipped)


def test_one_crashed_pod_is_sev2_with_the_pod_named_and_no_page(service):
    incident = service.incident(opened(service, "E"))

    assert incident.severity == SEV_2 and incident.notify == "ticket"
    assert incident.blast_radius["scope"] == POD
    assert incident.blast_radius["scope_name"] == "payments-api-7d9f8c6b5-x4k2p"
    assert "payments-api-7d9f8c6b5-x4k2p" in incident.severity_reason
    assert incident.cause is None  # the service is not named as the cause


def test_a_page_burn_is_sev1_with_the_threshold_shown(service):
    incident = service.incident(opened(service, "A"))

    assert incident.severity == SEV_1
    assert "14.4x" in incident.severity_reason and "14.4x" in incident.severity_threshold
    assert incident.events[-1].event_type == h.SEVERITY_CHANGED


def test_retries_show_both_rates_the_factors_and_their_counters(service):
    amplification = service.incident(opened(service, "D")).amplification

    assert amplification["measured"]
    assert (amplification["attempts"], amplification["retries"]) == (32400, 2400)
    assert amplification["counter_series"]  # the series the figures came from
    assert amplification["failed_attempts"] == 3600
    assert amplification["failed_attempt_rate"] == pytest.approx(0.111, abs=0.001)
    assert amplification["attempts_per_failed_request"] == 3
    assert amplification["load_amplification"] == pytest.approx(1.08, abs=0.005)
    assert amplification["user_visible_error_rate"] == pytest.approx(0.04)  # what the budget is charged on


def test_a_failing_canary_is_sev2_confined_to_the_subset(service):
    incident = service.incident(opened(service, "B"))

    assert incident.severity == SEV_2 and incident.blast_radius["scope"] == "canary subset"


def test_the_blast_radius_is_not_widened_to_the_constrained_callee_or_neighbours(service):
    radius = service.incident(opened(service, "A")).blast_radius

    assert radius["services"] == ["gateway-edge", "payments-api"]
    assert radius["called_dependency"] == "ledger-service"
    assert "kyc-service" in {item["service"] for item in radius["left_out"]}
    assert radius["user_visible_failures"] == 4260 and radius["routes"]


def test_naming_a_cause_in_review_moves_unattributed_to_sev2(service):
    incident_id = opened(service, "C")
    assert service.incident(incident_id).severity == UNATTRIBUTED

    cause = CauseReview(
        actor=SRE, object_kind="EnvoyFilter", object_name="gateway-local-ratelimit", field="token_bucket.tokens_per_fill",
        previous_value="150", current_value="70", change_event="e19b7d3", ruled_out=("ledger-service: healthy",),
    )
    incident = service.review_cause(incident_id, cause)

    assert incident.severity == SEV_2 and incident.events[-1].actor == "auto-agent"
    assert incident.events[-1].data["previous"] == UNATTRIBUTED


def test_a_human_changes_the_severity_with_a_reason_and_it_stands(service):
    incident_id = opened(service, "C")

    incident = service.change_severity(incident_id, SRE, "SEV-1", "merchants are calling support")
    assert incident.severity == "SEV-1" and incident.severity_set_by_human
    assert incident.events[-1].data["previous"] == UNATTRIBUTED and incident.events[-1].actor == SRE

    cause = CauseReview(
        actor=SRE, object_kind="EnvoyFilter", object_name="gateway-local-ratelimit", field="token_bucket.tokens_per_fill",
        previous_value="150", current_value="70", change_event="e19b7d3", ruled_out=("ledger-service: healthy",),
    )
    assert service.review_cause(incident_id, cause).severity == "SEV-1"  # the platform does not override a human


@pytest.mark.parametrize(
    "actor, severity, reason, refusal",
    [(SRE, "SEV-9", "x", InvalidInput), (SRE, "SEV-2", "", InvalidInput), (OWNER, "SEV-2", "x", NotPermitted)],
)
def test_a_severity_change_needs_a_known_severity_a_reason_and_the_permission(service, actor, severity, reason, refusal):
    incident_id = opened(service, "A")

    with pytest.raises(refusal):
        service.change_severity(incident_id, actor, severity, reason)
    assert service.incident(incident_id).severity == SEV_1


def test_the_engineering_manager_may_change_severity(service):
    assert service.change_severity(opened(service, "A"), MANAGER, "SEV-2", "contained by the fallback").severity == "SEV-2"


def test_many_errors_alone_never_raise_severity(shipped):
    indicator = {"fired_tiers": [], "user_visible_errors": 300_000, "burn_rate": 0.9, "error_rate": 0.0}
    blast = {"scope": POD, "scope_name": "batch-job-1"}

    assert decide_severity(indicator, blast, True, shipped.burn_rate_ladder).severity == SEV_2


def test_the_dependency_graph_follows_callers_only():
    spans = [
        TraceSpan("1", "t", "a", None, "gateway", "SERVER", "OK", {}),
        TraceSpan("2", "t", "b", "a", "api", "SERVER", "OK", {}),
        TraceSpan("3", "t", "c", "b", "api", "CLIENT", "ERROR", {"server.address": "ledger"}),
    ]
    graph = dependency_graph(spans)

    assert graph.callers_of("api") == ["gateway"]
    assert graph.path_to_users("api", "gateway") == ["gateway", "api"]  # the callee is not on the path
