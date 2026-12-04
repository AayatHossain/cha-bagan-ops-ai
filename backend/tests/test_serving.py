"""Serving the API as several instances on one database (statement R17): readiness, the shared outbox, idempotency."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from chabagan.adapters.api import create_app
from chabagan.adapters.serving_config import load_serving_config
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_readiness import probe_database
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.remediation.outbox import OutboxEntry
from chabagan.core.serving.readiness import DEGRADED, FAILING, NOT_READY, READY, DependencyState, ReadinessLimits, assess_readiness
from chabagan.settings import PROJECT_ROOT, Settings, shipped_config
from chabagan.wiring import build_platform

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
LIMITS = ReadinessLimits(worker_heartbeat_max_age=timedelta(seconds=15), oldest_waiting_max_age=timedelta(seconds=120))
BACKEND = PROJECT_ROOT / "backend"


def _healthy(**changes) -> DependencyState:
    state = DependencyState(database_problem=None, worker_last_seen=NOW - timedelta(seconds=2))
    return replace(state, **changes)


def _check(readiness, name):
    return next(check for check in readiness.checks if check.name == name)


# ---- The readiness rules (core) ----

def test_fresh_heartbeat_and_empty_queue_is_ready():
    readiness = assess_readiness(_healthy(), LIMITS, NOW)

    assert readiness.status == READY and readiness.ready and readiness.problems() == []


def test_a_stale_worker_heartbeat_makes_the_instance_not_ready_and_says_why():
    readiness = assess_readiness(_healthy(worker_last_seen=NOW - timedelta(seconds=40)), LIMITS, NOW)

    assert readiness.status == NOT_READY and not readiness.ready
    assert _check(readiness, "worker").state == FAILING
    assert "40s" in readiness.problems()[0] and "15s" in readiness.problems()[0]


def test_a_worker_that_never_ran_is_not_ready():
    readiness = assess_readiness(_healthy(worker_last_seen=None), LIMITS, NOW)

    assert not readiness.ready and "no worker has ever written a heartbeat" in _check(readiness, "worker").detail


def test_an_action_waiting_too_long_makes_the_instance_not_ready():
    stuck = _healthy(waiting_actions=3, oldest_waiting_since=NOW - timedelta(minutes=5))

    readiness = assess_readiness(stuck, LIMITS, NOW)

    assert not readiness.ready and _check(readiness, "action_queue").state == FAILING
    assert "3 action(s) waiting" in _check(readiness, "action_queue").detail


def test_a_young_queue_is_fine():
    readiness = assess_readiness(_healthy(waiting_actions=1, oldest_waiting_since=NOW - timedelta(seconds=5)), LIMITS, NOW)

    assert readiness.ready and _check(readiness, "action_queue").state == "ok"


def test_a_database_failure_is_not_ready_and_names_the_database():
    readiness = assess_readiness(DependencyState(database_problem="OperationalError: disk I/O error"), LIMITS, NOW)

    assert not readiness.ready
    assert readiness.problems()[0].startswith("database: ") and "disk I/O error" in readiness.problems()[0]


def test_an_open_model_breaker_is_degraded_not_unready_because_the_rules_take_over():
    readiness = assess_readiness(_healthy(model_breaker_refusal="the breaker is open"), LIMITS, NOW)

    assert readiness.status == DEGRADED and readiness.ready
    assert _check(readiness, "model").state == DEGRADED


def test_the_shipped_serving_config_loads():
    config = load_serving_config(shipped_config("serving.yaml"))

    assert config.limits.worker_heartbeat_max_age > timedelta(0) and config.database_timeout_seconds > 0


# ---- The database probe (adapter) ----

def test_the_probe_reads_and_writes_without_changing_anything(tmp_path):
    path = tmp_path / "platform.db"
    SqliteAuditStore(path)

    assert probe_database(path, 1) is None
    with closing(sqlite3.connect(path)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "readiness_write_probe" not in tables


def test_the_probe_reports_a_missing_database_and_does_not_create_it(tmp_path):
    path = tmp_path / "gone.db"

    assert probe_database(path, 1) is not None
    assert not path.exists()


def test_the_probe_reports_a_database_that_cannot_be_written(tmp_path):
    path = tmp_path / "platform.db"
    SqliteAuditStore(path)
    os.chmod(path, stat.S_IREAD)
    try:
        assert "readonly" in probe_database(path, 1)
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def test_the_probe_reports_a_database_held_by_another_writer(tmp_path):
    path = tmp_path / "platform.db"
    SqliteAuditStore(path)
    with closing(sqlite3.connect(path, isolation_level=None)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        problem = probe_database(path, 0.2)
        holder.execute("ROLLBACK")

    assert "locked" in problem


# ---- The endpoints ----

def _settings(database, config_path) -> Settings:
    # No agent file: the rules read the evidence, so no test calls a model.
    return Settings(database_path=database, slo_config_path=config_path, fixtures_dir=PROJECT_ROOT / "fixtures")


def test_ready_answers_503_until_the_worker_has_a_fresh_heartbeat(fresh_database, config_path):
    client = TestClient(create_app(_settings(fresh_database, config_path)))

    before = client.get("/api/ready")
    SqliteAuditStore(fresh_database).heartbeat(datetime.now(timezone.utc))
    after = client.get("/api/ready")

    assert before.status_code == 503 and any(problem.startswith("worker: ") for problem in before.json()["problems"])
    assert after.status_code == 200 and after.json()["status"] == READY
    assert client.get("/api/health").status_code == 200


def test_any_instance_serves_any_request_and_a_replayed_key_is_applied_once(fresh_database, config_path):
    """Two API instances and a separate worker on one database file, as stack/serve.py runs them."""
    settings = _settings(fresh_database, config_path)
    first, second = TestClient(create_app(settings)), TestClient(create_app(settings))
    worker = build_platform(settings)
    incident, action = _approved_fix(first, "corrected/A")
    body = {"actor": "sre-demo", "plan_id": incident["plan"]["id"], "action_id": action["id"], "idempotency_key": "r17-test-key"}
    url = f"/api/incidents/{incident['id']}/actions"

    queued = first.post(url, json=body).json()
    worker.remediation.run_pending()
    replayed = second.post(url, json=body).json()

    final = second.get(f"/api/incidents/{incident['id']}").json()
    types = [event["event_type"] for event in final["history"] if event["data"].get("idempotency_key") == "r17-test-key"]
    assert queued["replayed"] is False and replayed["replayed"] is True
    assert replayed["outcome"]["outcome"] == "applied"
    assert [item["idempotency_key"] for item in final["executions"]] == ["r17-test-key"]
    assert types.count("action_executed") == 1 and types.count("action_replayed") == 1


def _approved_fix(client, dataset_id: str) -> tuple[dict, dict]:
    (decision,) = client.post("/api/replays", json={"dataset": dataset_id, "actor": "sre-demo"}).json()
    incident = client.get(f"/api/incidents/{decision['incident_id']}").json()
    cause, first = incident["cause"], incident["cause"]["fields"][0]
    review = {"actor": "sre-demo", "object_kind": cause["object_kind"], "object_name": cause["object_name"], "field": first["field"],
              "previous_value": first["previous_value"], "current_value": first["current_value"], "change_event": cause["change_event"]}
    client.post(f"/api/incidents/{incident['id']}/attribution", json=review)
    incident = client.post(f"/api/incidents/{incident['id']}/plans", json={"actor": "sre-demo"}).json()
    action = next(item for item in incident["plan"]["actions"] if item["step"] == "roll_back")
    decision = {"actor": "sre-demo", "decision": "approve", "action_id": action["id"], "reason": "test"}
    return client.post(f"/api/incidents/{incident['id']}/approvals", json=decision).json(), action


# ---- Two processes on one database file ----

_CLAIMER = """
import json, sys
from datetime import datetime, timezone
from chabagan.adapters.sqlite_audit import SqliteAuditStore
store = SqliteAuditStore(sys.argv[1])
claimed = []
while True:
    entry = store.claim_next(datetime.now(timezone.utc), stale_after_seconds=3600)
    if entry is None:
        break
    store.heartbeat(datetime.now(timezone.utc))
    store.finish(entry.key, {"outcome": "applied", "by": sys.argv[2]})
    claimed.append(entry.key)
print(json.dumps(claimed))
"""


def test_two_processes_on_one_database_never_claim_the_same_action(tmp_path):
    path = tmp_path / "platform.db"
    store = SqliteAuditStore(path)
    keys = [f"key-{number}" for number in range(60)]
    for key in keys:
        event = HistoryEvent(incident_id=f"INC-{key}", entity_id=key, event_type="status_changed", actor="sre-demo",
                             role="sre_on_call", at=NOW, note="queued")
        store.append([event], 0, [OutboxEntry(key=key, incident_id=f"INC-{key}", action_id=key, payload={}, created_at=NOW)])

    workers = [subprocess.Popen([sys.executable, "-c", _CLAIMER, str(path), name], cwd=BACKEND, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True) for name in ("worker-a", "worker-b")]
    outputs = [worker.communicate(timeout=120) for worker in workers]

    assert all(worker.returncode == 0 for worker in workers), [error for _, error in outputs]
    claimed = [json.loads(out) for out, _ in outputs]
    assert sorted(claimed[0] + claimed[1]) == sorted(keys)  # every action claimed exactly once
    assert not set(claimed[0]) & set(claimed[1])
