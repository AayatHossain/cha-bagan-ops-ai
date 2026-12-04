"""Replaying fixtures into the store: times normalised to UTC, and safe to replay twice."""
from datetime import datetime, timedelta, timezone

from chabagan.adapters.fixtures import PART1, read_scenario
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.core.model import DatasetContents

from conftest import FIXTURES_DIR
from factories import START, request


def test_fixture_times_are_stored_in_utc(store):
    dataset = store.get_dataset("part1/A")
    # The fixture window is 02:00-02:05 at +06:00, which is 20:00-20:05 UTC the day before.
    assert dataset.window_start == datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
    assert dataset.window_end - dataset.window_start == timedelta(minutes=5)


def test_replaying_a_scenario_twice_does_not_duplicate_it(tmp_path):
    store = SqliteMetricsStore(tmp_path / "replay.db")
    contents = read_scenario(FIXTURES_DIR, PART1, "B")
    dataset = contents.dataset

    store.replace_dataset(contents)
    store.replace_dataset(contents)

    stored = store.request_observations(dataset.id, "payments-api", dataset.window_start, dataset.window_end)
    assert len(stored) == len(contents.requests) == 30_000
    assert store.metric_series(dataset.id) == list(contents.metric_series)
    assert store.service_directory(dataset.id) == list(contents.services)
    assert [d.id for d in store.list_datasets()] == ["part1/B"]


def test_metric_series_and_the_service_directory_are_stored(store):
    names = {series.name for series in store.metric_series("corrected/D")}
    assert {"envoy_cluster_upstream_rq_total", "envoy_cluster_upstream_rq_retry"} <= names

    directory = {entry.id: entry.edge_path for entry in store.service_directory("corrected/D")}
    assert directory["payments-api"] is True
    assert directory["settlement-service"] is False

    assert store.request_counts("corrected/D") == {"payments-api": 32_400}


def test_store_returns_only_the_service_and_time_range_asked_for(tmp_path):
    store = SqliteMetricsStore(tmp_path / "range.db")
    dataset = read_scenario(FIXTURES_DIR, PART1, "A").dataset
    other_service = request(3, at=START)
    other_service = type(other_service)(**{**other_service.__dict__, "service": "settlement-service"})
    requests = [
        request(1, at=START),
        request(2, at=START + timedelta(seconds=0.5)),
        request(4, at=START + timedelta(seconds=1)),
        other_service,
    ]
    store.replace_dataset(DatasetContents(dataset, requests))

    found = store.request_observations(dataset.id, "payments-api", START, START + timedelta(seconds=1))
    assert [r.id for r in found] == ["REQ-00001", "REQ-00002"]
    assert found[1].timestamp == START + timedelta(seconds=0.5)


def test_evidence_is_stored_and_a_replay_does_not_duplicate_it(tmp_path):
    contents = read_scenario(FIXTURES_DIR, "corrected", "H")
    evidence = SqliteEvidenceStore(tmp_path / "evidence.db")
    evidence.replace_evidence(contents)
    evidence.replace_evidence(contents)

    assert evidence.log_lines(contents.dataset.id) == list(contents.log_lines)
    assert evidence.trace_spans(contents.dataset.id) == list(contents.trace_spans)
    assert evidence.config_revisions(contents.dataset.id) == list(contents.config_revisions)
    assert evidence.remediation_attempts(contents.dataset.id) == list(contents.remediation_attempts)
