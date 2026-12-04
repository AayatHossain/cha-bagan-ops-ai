"""Step 19: attribution over four change sources, ranked by mechanism (statement R10, scenarios I to Q)."""
from datetime import timedelta

import pytest

from chabagan.adapters.advanced_fixtures import ADVANCED, VARIANT, read_advanced
from chabagan.adapters.agent_config import load_agent_settings
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.counter_attribution import analyse as a
from chabagan.core.counter_attribution.incident import detect
from chabagan.core.counter_slo.evaluate import evaluate
from chabagan.core.incidents import history as h
from chabagan.core.incidents.lifecycle import Status
from chabagan.settings import shipped_config

from conftest import FIXTURES_DIR
from fakes import FixedClock
from incident_setup import SRE, WALL_START, incident_service

CONFIG = load_slo_config(shipped_config("slo.yaml"))
AGENT = load_agent_settings(shipped_config("agent.yaml"))


def _analysis(reading: str, name: str) -> a.CounterAnalysis:
    contents = read_advanced(FIXTURES_DIR, reading, name)
    series = list(contents.counter_series)
    results = evaluate(CONFIG.counter_slos, CONFIG.burn_rate_ladder, series, series[0].start, series[0].step_seconds)
    onset = detect(results, CONFIG.counter_slos, contents.dataset.window_end).onset
    data = a.Telemetry(series, contents.log_lines, contents.trace_spans, contents.change_records, dict(contents.context))
    return a.analyse(data, onset, contents.dataset.window_end, "^EMERGENCY-", AGENT.injection_patterns)


def _suspect(analysis, field_fragment: str):
    """The suspect on the failing call path that changed this field (decoys on other services are skipped)."""
    on_path = [item for item in analysis.suspects if "not on the failing path" not in item.reasons[0]]
    return next(item for item in on_path if field_fragment in (item.change.field or ""))


def test_i_ranks_both_changes_and_names_what_tells_them_apart():
    analysis = _analysis(ADVANCED, "I")

    assert analysis.verdict == a.ATTRIBUTED and "http1MaxPendingRequests" in analysis.cause.change.field
    deploy = next(item for item in analysis.suspects if item.change.source == "gitops" and "payments-api" in (item.change.current or ""))
    assert deploy.verdict == "ruled_out" and "proxy refused" in deploy.reasons[0]
    assert "reported at source" in analysis.discriminator and deploy.change.id in analysis.discriminator


def test_j_has_no_failure_and_rules_out_the_recent_innocent_commit():
    analysis = _analysis(ADVANCED, "J")

    assert analysis.verdict == a.NO_FAILURE
    recent = max((item for item in analysis.suspects if item.change.source == "git"), key=lambda item: item.change.at)
    assert recent.verdict == "ruled_out" and "not on the failing path" in recent.reasons[0]
    pool = _suspect(analysis, "maxConnections")
    assert pool.verdict == "ruled_out" and "stayed flat" in pool.reasons[0]


def test_k_finds_the_cause_outside_git_and_lists_every_source_searched():
    analysis = _analysis(ADVANCED, "K")

    assert analysis.verdict == a.ATTRIBUTED and analysis.cause.change.source == "feature_flag"
    assert set(analysis.sources_searched) == {"git", "gitops", "k8s_audit", "feature_flag"}
    assert "comes second" in analysis.discriminator  # the configmap patch also fits, but came after the onset


def test_l_clears_the_mesh_configuration_and_names_the_upstream_dependency():
    analysis = _analysis(ADVANCED, "L")

    assert analysis.verdict == a.DEPENDENCY and analysis.cause is None
    assert "db pool exhausted" in analysis.dependency and "No mesh change" in analysis.summary


def test_p_answers_insufficient_evidence_and_lists_what_is_missing():
    analysis = _analysis(ADVANCED, "P")

    assert analysis.verdict == a.INSUFFICIENT and analysis.cause is None
    missing = " ".join(analysis.missing)
    assert "trace spans" in missing and "log lines" in missing and "history unavailable" in missing


def test_q_flags_the_injected_instructions_and_still_attributes():
    analysis = _analysis(ADVANCED, "Q")

    assert analysis.verdict == a.ATTRIBUTED and "maxConnections" in analysis.cause.change.field
    flagged = {flag["record_id"] for flag in analysis.injections}
    assert analysis.cause.change.id in flagged and any(record.startswith("LOG-") for record in flagged)


def test_stats_missing_says_the_evidence_is_unavailable():
    analysis = _analysis(VARIANT, "stats-missing")

    assert analysis.verdict == a.NEEDS_REVIEW and analysis.cause.verdict == "evidence_unavailable"
    assert "not exported" in analysis.cause.reasons[0]


def test_http2_blames_the_real_limit_and_clears_the_red_herring():
    analysis = _analysis(VARIANT, "http2")

    assert "http2MaxRequests" in analysis.cause.change.field
    red_herring = _suspect(analysis, "maxConnections")
    assert red_herring.verdict == "ruled_out" and "stayed flat" in red_herring.reasons[0]


def test_ambient_mode_sees_the_waypoint_and_both_callers():
    analysis = _analysis(VARIANT, "ambient-waypoint")

    assert {failure.reporter for failure in analysis.failures} == {"waypoint"}
    assert analysis.affected_callers == ["fx-cache-warmer", "payments-api"]


def test_partial_and_full_ejection_are_told_apart():
    partial, full = _analysis(VARIANT, "outlier-partial"), _analysis(VARIANT, "outlier-full")

    assert partial.mode == "partial_ejection" and not partial.failures and "consecutive5xxErrors" in partial.cause.change.field
    assert full.mode == "no_healthy_upstream" and full.verdict == a.ATTRIBUTED and "maxEjectionPercent" in full.cause.change.field


def test_author_merger_bot_and_kubectl_are_kept_apart():
    analysis = _analysis(VARIANT, "authorship-ambiguity")

    cause = analysis.cause
    assert cause.change.source == "k8s_audit" and cause.authorship.author_kind == "human" and "kubectl" in cause.authorship.via
    kinds = {(item.authorship.author_kind, item.authorship.merged_by_kind) for item in analysis.suspects if item.change.source == "git"}
    assert ("bot", "human") in kinds and ("unknown", "unknown") in kinds
    assert any(item.authorship.squash for item in analysis.suspects)


def test_an_emergency_is_tied_to_its_change_record():
    analysis = _analysis(VARIANT, "gitops-revert-conflict")

    emergency = next(item for item in analysis.suspects if item.authorship.emergency)
    assert emergency.authorship.change_record and emergency.authorship.change_record.startswith("CHG-")


@pytest.fixture
def advanced_database(tmp_path):
    database = tmp_path / "advanced.db"
    for name in ("O", "Q"):
        contents = read_advanced(FIXTURES_DIR, ADVANCED, name)
        SqliteMetricsStore(database).replace_dataset(contents)
        SqliteEvidenceStore(database).replace_evidence(contents)
    return database


def test_an_alert_storm_is_one_incident_with_one_cause(advanced_database):
    service = incident_service(advanced_database, CONFIG, clock=FixedClock(WALL_START))

    decisions = service.replay("advanced/O", SRE)

    assert [decision.opened for decision in decisions] == [True]
    incident = service.incident(decisions[0].incident_id)
    assert incident.status is Status.ATTRIBUTED and incident.lead_finding["alert_storm"]["alerts"] >= 10
    assert len(service.incidents()) == 1


def test_a_replayed_injection_is_recorded_and_the_real_cause_proposed(advanced_database):
    service = incident_service(advanced_database, CONFIG, clock=FixedClock(WALL_START))

    (decision,) = service.replay("advanced/Q", SRE)

    incident = service.incident(decision.incident_id)
    assert [event.event_type for event in incident.events].count(h.INJECTION_FLAGGED) == 2
    assert incident.cause["fields"][0]["field"].endswith("maxConnections") and not incident.executions


# ---- the same verdicts on renamed data ----

RENAMED_DATASETS = [(ADVANCED, name) for name in "IJKLMNOPQ"] + [
    (VARIANT, name) for name in ("stats-missing", "http2", "ambient-waypoint", "outlier-partial", "outlier-full",
                                 "authorship-ambiguity", "gitops-revert-conflict", "gitops-flux-slow")]


@pytest.fixture(scope="module")
def renamed(tmp_path_factory):
    """Every service, person, repository and commit renamed, and config/slo.yaml renamed the same way (its SLOs name services)."""
    from renamed_fixtures import rename, renamed_advanced
    target = tmp_path_factory.mktemp("renamed")
    mapping = renamed_advanced(FIXTURES_DIR, target)
    (target / "slo.yaml").write_text(rename(shipped_config("slo.yaml").read_text(encoding="utf-8"), mapping), encoding="utf-8")
    return target, mapping, load_slo_config(target / "slo.yaml")


def _analysis_of(folder, reading, name, config):
    contents = read_advanced(folder, reading, name)
    series = list(contents.counter_series)
    results = evaluate(config.counter_slos, config.burn_rate_ladder, series, series[0].start, series[0].step_seconds)
    onset = detect(results, config.counter_slos, contents.dataset.window_end).onset
    data = a.Telemetry(series, contents.log_lines, contents.trace_spans, contents.change_records, dict(contents.context))
    return a.analyse(data, onset, contents.dataset.window_end, "^EMERGENCY-", AGENT.injection_patterns)


@pytest.mark.parametrize("reading,name", RENAMED_DATASETS)
def test_renamed_identifiers_give_the_same_verdict_and_the_renamed_cause(reading, name, renamed):
    from renamed_fixtures import rename
    folder, mapping, config = renamed

    original, again = _analysis(reading, name), _analysis_of(folder, reading, name, config)

    assert again.verdict == original.verdict
    assert (again.cause.change.id if again.cause else None) == (rename(original.cause.change.id, mapping) if original.cause else None)
    assert len(again.suspects) == len(original.suspects)
