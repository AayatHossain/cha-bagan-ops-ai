"""Step 17: the Part II data (scenarios I to Q and the variants) loads, translated at the edge."""
import json
from datetime import timedelta

import pytest

from chabagan.adapters.advanced_fixtures import ADVANCED, VARIANT, available_advanced, read_advanced
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore

from conftest import FIXTURES_DIR

INDEX = json.loads((FIXTURES_DIR / "advanced" / "index.json").read_text(encoding="utf-8"))
COUNTS = {item["id"]: item["counts"] for item in INDEX["scenarios"]}
GAP = (3920, 3921)  # the scrape gap in every series of the shipped files


@pytest.fixture(scope="module")
def loaded():
    return {f"{reading}/{name}": read_advanced(FIXTURES_DIR, reading, name) for reading, name in available_advanced(FIXTURES_DIR)}


def test_all_nine_scenarios_and_ten_variants_load(loaded):
    readings = [key.split("/")[0] for key in loaded]
    assert readings.count(ADVANCED) == 9 and readings.count(VARIANT) == 10


@pytest.mark.parametrize("scenario", sorted(COUNTS))
def test_each_scenario_holds_what_its_index_lists(loaded, scenario):
    contents, counts = loaded[f"{ADVANCED}/{scenario}"], COUNTS[scenario]

    assert len(contents.counter_series) == counts["counter_series"]
    assert all(len(series.values) == counts["points_per_series"] for series in contents.counter_series)
    assert len(contents.trace_spans) == counts["otlp_spans"] and len(contents.log_lines) == counts["otlp_logs"]
    assert len(contents.change_records) == counts["change_events"]
    assert {change.source for change in contents.change_records} == set(counts["change_sources"])
    assert contents.requests == [] and contents.dataset.window_end - contents.dataset.window_start == timedelta(hours=72)


def test_a_scrape_gap_is_kept_as_missing_points_not_zeros(loaded):
    series = loaded[f"{ADVANCED}/I"].counter_series

    assert all(all(item.values[point] is None for point in GAP) for item in series)
    assert all(item.values[GAP[0] - 1] is not None for item in series)


def test_git_events_become_revisions_with_their_values(loaded):
    contents = loaded[f"{ADVANCED}/I"]
    git = [change for change in contents.change_records if change.source == "git" and change.target.endswith("ledger-service")]
    revision = next(item for item in contents.config_revisions if item.commit_sha == git[0].id)

    assert (revision.object_kind, revision.object_name) == ("DestinationRule", "ledger-service")
    assert (revision.previous_value, revision.current_value) == (git[0].previous, git[0].current)
    assert revision.field == git[0].field and revision.repository == "infra/mesh"


def test_changes_outside_git_are_kept_from_the_flag_and_the_audit_log(loaded):
    changes = loaded[f"{ADVANCED}/K"].change_records

    flag = next(change for change in changes if change.target == "flag/ledger.strict-idempotency")
    audit = next(change for change in changes if change.source == "k8s_audit" and change.details.get("verb") == "patch")
    assert (flag.previous, flag.current) == ("off", "on") and "no Git commit" in audit.message


def test_both_status_code_names_and_the_mislabelled_service_are_read_alike(loaded):
    contents = loaded[f"{ADVANCED}/I"]

    assert not any("http.status_code" in span.attributes for span in contents.trace_spans)
    ledger_calls = [span for span in contents.trace_spans if span.span_kind == "CLIENT" and span.attributes.get("server.address") == "ledger-service"]
    assert ledger_calls and all("http.response.status_code" in span.attributes for span in ledger_calls)
    assert {line.service for line in contents.log_lines} == {"payments-api"}  # one record named it Service_Name


def test_a_broken_trace_parent_stays_visible(loaded):
    orphans = [span for span in loaded[f"{ADVANCED}/I"].trace_spans if span.span_kind == "CLIENT" and span.parent_span_id is None]

    assert orphans  # the CLIENT span with an empty parentSpanId is kept as it came


def test_the_environment_and_controllers_are_kept(loaded):
    window = loaded[f"{VARIANT}/gitops-sync-window"]
    flux = loaded[f"{VARIANT}/gitops-flux-slow"].controllers[0]

    assert window.context["sync_windows"][0]["kind"] == "deny" and window.controllers[0].self_heal
    assert (flux.kind, flux.interval_seconds) == ("Kustomization", 600)
    assert loaded[f"{VARIANT}/ambient-waypoint"].context["mesh_mode"] == "ambient"


def test_a_stored_dataset_reads_back_the_same(loaded, tmp_path):
    contents = loaded[f"{ADVANCED}/M"]
    store, evidence = SqliteMetricsStore(tmp_path / "db"), SqliteEvidenceStore(tmp_path / "db")
    store.replace_dataset(contents)
    evidence.replace_evidence(contents)

    assert store.counter_series("advanced/M") == list(contents.counter_series)
    assert evidence.change_records("advanced/M") == list(contents.change_records)
    assert store.dataset_context("advanced/M") == dict(contents.context)
    assert evidence.controllers("advanced/M") == list(contents.controllers)
