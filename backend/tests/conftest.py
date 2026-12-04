"""Shared test setup: a store holding the fixtures, and a fixed SLO configuration."""
import os
import shutil
from pathlib import Path

import pytest

from chabagan.adapters.fixtures import READINGS, available_scenarios, read_scenario
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.observe import observe
from chabagan.settings import Settings

# The tests never send the platform's own telemetry to a running Collector (tests that need it pass fakes).
os.environ.setdefault("CHABAGAN_SELF_TELEMETRY", "0")

# CHABAGAN_FIXTURES points the tests at regenerated fixtures (another --seed).
FIXTURES_DIR = Settings.from_env().fixtures_dir

# The tests use their own copy of the configuration, so editing
# config/slo.yaml for a demo cannot break them.
SLO_YAML = """
services:
  payments-api:
    edge_path: true
    measured_at: gateway-edge
    objective: 0.999
    window_days: 30
exclusions:
  - id: canary-route
    enabled: true
    match: { is_canary: true }
    counters: { label: { rollout: canary } }
  - id: mesh-local-rate-limit
    enabled: true
    match: { mesh_rejected: true }
    counters: { label: { status: "429" } }
  - id: retried-attempt
    enabled: true
    match: { attempt_number_gt: 1 }
    counters: { extra_attempts: envoy_cluster_upstream_rq_retry, extra_successes: envoy_cluster_upstream_rq_retry_success }
metric_path:
  requests_counter: http_requests_total
  errors_counter: http_requests_errors_total
  service_label: service
  measured_at_label: source
  workload_label: workload
burn_rate_ladder:
  - { tier: 1, long: 1h, short: 5m,  factor: 14.4, action: page }
  - { tier: 2, long: 6h, short: 30m, factor: 6,    action: page }
  - { tier: 3, long: 1d, short: 2h,  factor: 3,    action: page }
  - { tier: 4, long: 3d, short: 6h,  factor: 1,    action: page }
missing_history: rate_held
timezone:
  display: "+06:00"
"""


@pytest.fixture(scope="session")
def database_path(tmp_path_factory) -> Path:
    """A database holding every Part I scenario in both readings."""
    path = tmp_path_factory.mktemp("data") / "test.db"
    store, evidence = SqliteMetricsStore(path), SqliteEvidenceStore(path)
    for reading in READINGS:
        for scenario in available_scenarios(FIXTURES_DIR, reading):
            contents = read_scenario(FIXTURES_DIR, reading, scenario)
            store.replace_dataset(contents)
            evidence.replace_evidence(contents)
    return path


@pytest.fixture(scope="session")
def store(database_path) -> SqliteMetricsStore:
    return SqliteMetricsStore(database_path)


@pytest.fixture(scope="session")
def evidence(database_path) -> SqliteEvidenceStore:
    return SqliteEvidenceStore(database_path)


@pytest.fixture
def config_path(tmp_path) -> Path:
    path = tmp_path / "slo.yaml"
    path.write_text(SLO_YAML, encoding="utf-8")
    return path


@pytest.fixture
def config(config_path):
    return load_slo_config(config_path)


@pytest.fixture
def observe_payments(store):
    """Run the Observe stage on one scenario and return the payments-api result."""

    def run(config, scenario: str, reading: str = "part1"):
        dataset = store.get_dataset(f"{reading}/{scenario}")
        return observe(dataset, config, store).services[0]

    return run


@pytest.fixture(scope="session")
def corrected_database(tmp_path_factory) -> Path:
    """A database holding the corrected scenarios only: the template the incident tests copy."""
    path = tmp_path_factory.mktemp("incidents") / "template.db"
    store, evidence = SqliteMetricsStore(path), SqliteEvidenceStore(path)
    for scenario in available_scenarios(FIXTURES_DIR, "corrected"):
        contents = read_scenario(FIXTURES_DIR, "corrected", scenario)
        store.replace_dataset(contents)
        evidence.replace_evidence(contents)
    return path


@pytest.fixture
def fresh_database(corrected_database, tmp_path) -> Path:
    """A private copy, so the incidents one test opens never reach another test."""
    copy = tmp_path / "platform.db"
    shutil.copyfile(corrected_database, copy)
    return copy
