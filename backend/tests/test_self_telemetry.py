"""The platform watching itself (statement R13, 14B): its own spans, metrics and logs, the alert inputs, the dashboard."""
import re
from pathlib import Path
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.logs.export import LogRecordExporter, LogRecordExportResult
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from chabagan.adapters.advanced_fixtures import read_advanced
from chabagan.adapters.api_platform import _degraded, platform_router
from chabagan.adapters.platform_watch import PlatformWatch, Probe
from chabagan.adapters.self_instrument import instrument
from chabagan.adapters.self_telemetry import Exporters, SelfTelemetry
from chabagan.adapters.self_telemetry_config import load_self_telemetry_config
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.counter_slo.observe import observe_counters
from chabagan.core.incidents.errors import InvalidInput
from chabagan.core.observe import observe
from chabagan.core.self_watch.reverts import ClusterWrite, current_reverts, reverts_seen
from chabagan.scenario_run import run_scenario
from chabagan.settings import PROJECT_ROOT, Settings, shipped_config
from chabagan.wiring import build_platform

from conftest import FIXTURES_DIR

OPERATOR = "sre-demo"
RULES_FILE = PROJECT_ROOT / "stack" / "rules" / "platform.yml"


# ---- fakes ----


class BrokenSpanExporter(SpanExporter):
    """A Collector that is down: every export raises."""

    def export(self, spans):
        raise ConnectionError("connection refused")

    def shutdown(self):
        pass


class RefusingLogExporter(LogRecordExporter):
    def export(self, batch):
        return LogRecordExportResult.FAILURE

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def _backends(down: set[str] = frozenset(), rules: list | None = None) -> httpx.Client:
    """Every backend answers ready unless named in `down`; Prometheus serves the given alert rules."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/rules":
            if "prometheus" in down:
                raise httpx.ConnectError("refused")
            watchdog = {"name": "PlatformWatchdog", "alerts": [{"labels": {}, "state": "firing"}]}
            return httpx.Response(200, json={"data": {"groups": [{"name": "cha-bagan-ops-alerts", "rules": [watchdog, *(rules or [])]}]}})
        port = request.url.port
        name = {13133: "collector", 9090: "prometheus", 3100: "loki", 3200: "tempo"}[port]
        if name in down:
            raise httpx.ConnectError("refused")
        return httpx.Response(200)
    return httpx.Client(transport=httpx.MockTransport(answer))


def _config(**changes):
    return replace(load_self_telemetry_config(shipped_config("telemetry.yaml")), enabled=False, service_name="test-platform", **changes)


def _settings(database, config_path) -> Settings:
    """The shipped agent limits and tool allowlist, with the rules reasoner: no test calls a model."""
    agent = yaml.safe_load(shipped_config("agent.yaml").read_text(encoding="utf-8"))
    agent["reasoning"] = {"adapter": "rules"}
    agent["agent"]["step_delay_seconds"] = 0
    agent_file = Path(database).with_name("agent.yaml")
    agent_file.write_text(yaml.safe_dump(agent), encoding="utf-8")
    return Settings(database_path=database, slo_config_path=config_path, fixtures_dir=FIXTURES_DIR, agent_config_path=agent_file)


@pytest.fixture
def observed(fresh_database, config_path):
    """A platform with its telemetry on, sending spans to memory, its dashboard on a bare app."""
    settings = _settings(fresh_database, config_path)
    platform = build_platform(settings)
    spans = InMemorySpanExporter()
    app = FastAPI()
    instrumented = instrument(platform, app, settings, _config(), Exporters(spans=spans), _backends())
    app.include_router(platform_router(platform, instrumented))
    return platform, instrumented, spans, TestClient(app)


def _span_names(instrumented, spans) -> list[str]:
    instrumented.telemetry.flush()
    return [span.name for span in spans.get_finished_spans()]


# ---- instrumentation never breaks the platform ----


def test_a_stage_runs_and_answers_when_the_collector_is_down():
    telemetry = SelfTelemetry(_config(), Exporters(spans=BrokenSpanExporter(), logs=RefusingLogExporter()))

    with telemetry.stage("observe"):
        answer = 6 * 7
    telemetry.flush()

    health = telemetry.export_health()
    assert answer == 42
    assert health["traces"]["failing"] and health["traces"]["items_dropped"] >= 1
    assert health["logs"]["failing"] and health["logs"]["items_dropped"] >= 1
    assert "ConnectionError" in health["traces"]["last_error"]


def test_a_whole_replay_runs_with_a_broken_collector(fresh_database, config_path):
    settings = _settings(fresh_database, config_path)
    platform = build_platform(settings)
    instrumented = instrument(platform, None, settings, _config(), Exporters(spans=BrokenSpanExporter(), logs=RefusingLogExporter()))

    (decision,) = platform.incidents.replay("corrected/A", OPERATOR)
    instrumented.telemetry.flush()

    assert decision.opened and platform.incidents.incident(decision.incident_id).status.value == "ATTRIBUTED"
    assert instrumented.telemetry.export_health()["traces"]["failing"]


def test_a_refusal_inside_a_stage_keeps_its_type_and_is_counted_as_refused():
    telemetry = SelfTelemetry(_config(), Exporters())

    with pytest.raises(InvalidInput):
        with telemetry.stage("plan"):
            raise InvalidInput("no cause", "confirm it first")

    assert 'outcome="refused"' in telemetry.metrics_text().decode()


# ---- spans per stage, per tool call and per model call ----


def test_a_replay_leaves_a_span_per_stage_and_per_reasoning_call(observed):
    platform, instrumented, spans, _client = observed

    platform.incidents.replay("corrected/A", OPERATOR)

    names = _span_names(instrumented, spans)
    for expected in ("stage replay", "stage observe", "stage attribute", "stage decide", "model attribution"):
        assert expected in names


def test_the_whole_chain_leaves_plan_gate_execute_and_verify_spans(observed):
    platform, instrumented, spans, _client = observed

    run_scenario(platform.incidents, platform.remediation, "corrected/A", OPERATOR)

    names = _span_names(instrumented, spans)
    for expected in ("stage plan", "stage gate", "stage approval", "stage remediate", "stage execute", "stage verify", "stage close"):
        assert expected in names


def test_an_agent_run_leaves_a_span_per_tool_call_and_per_policy_step(observed):
    platform, instrumented, spans, _client = observed
    (decision,) = platform.incidents.replay("corrected/A", OPERATOR)

    if not platform.agent_store.runs(decision.incident_id):  # the platform may already have started one by itself
        platform.agent.start(decision.incident_id, OPERATOR, "rules")
    platform.agent.run_queued()

    names = _span_names(instrumented, spans)
    assert "stage agent run" in names and "model agent step" in names
    assert any(name.startswith("tool ") for name in names)


def test_every_api_request_is_a_span_with_its_route_counted(observed):
    _platform, instrumented, spans, client = observed

    client.get("/api/platform/dashboard")

    assert "HTTP GET" in _span_names(instrumented, spans)
    assert 'route="/api/platform/dashboard"' in client.get("/metrics").text


# ---- the alert inputs ----


@dataclass
class FakeAudit:
    state: dict

    def queue_state(self) -> dict:
        return self.state


@dataclass
class FakePlatform:
    audit: FakeAudit
    incidents: object = None


NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _watch(queue_state: dict, started: datetime = NOW) -> PlatformWatch:
    clock = iter([started] + [NOW] * 10)
    return PlatformWatch(FakePlatform(FakeAudit(queue_state)), shipped_config("slo.yaml"), _config(), None, dict,
                         _backends(), now=lambda: next(clock))


def test_heartbeat_age_and_queue_age_are_measured_from_the_store():
    reading = _watch({
        "waiting": 3,
        "oldest_waiting_since": (NOW - timedelta(seconds=150)).isoformat(),
        "worker_last_seen": (NOW - timedelta(seconds=75)).isoformat(),
    }).worker_and_queue()

    assert reading["worker"]["heartbeat_age_seconds"] == 75 and not reading["worker"]["healthy"]
    assert reading["queue"]["depth"] == 3 and reading["queue"]["oldest_age_seconds"] == 150 and reading["queue"]["too_old"]


def test_a_worker_never_seen_counts_as_silent_since_this_instance_started():
    reading = _watch({"waiting": 0, "oldest_waiting_since": None, "worker_last_seen": None},
                     started=NOW - timedelta(seconds=90)).worker_and_queue()

    assert reading["worker"]["heartbeat_age_seconds"] == 90 and reading["queue"]["oldest_age_seconds"] == 0


@dataclass
class FakeIncident:
    id: str
    service: str
    dataset_id: str
    executions: list = field(default_factory=list)


def _applied(at: datetime, value: str = "200") -> FakeIncident:
    execution = {"action_id": "A1", "target": "DestinationRule/ledger", "outcome": "applied", "after": {"maxConnections": value},
                 "at": at.isoformat()}
    return FakeIncident("INC-1", "payments", "set-1", [execution])


def _controller_write(at: datetime, value: str) -> ClusterWrite:
    return ClusterWrite("set-1", "DestinationRule/ledger", "maxConnections", value, "argocd", at, self_healing=True)


def test_a_controller_putting_back_an_applied_value_is_a_current_revert():
    incident = _applied(NOW)

    (revert,) = current_reverts([incident], [_controller_write(NOW + timedelta(seconds=30), "20")])

    assert (revert.incident_id, revert.controller, revert.applied_value, revert.live_value) == ("INC-1", "argocd", "200", "20")


def test_the_revert_ends_when_the_applied_value_is_live_again():
    incident = _applied(NOW)
    writes = [_controller_write(NOW + timedelta(seconds=30), "20"), _controller_write(NOW + timedelta(seconds=90), "200")]

    assert current_reverts([incident], writes) == []
    assert reverts_seen([incident], writes) == 1


def test_a_controller_write_before_the_action_or_with_the_same_value_is_no_revert():
    incident = _applied(NOW)

    assert current_reverts([incident], [_controller_write(NOW - timedelta(seconds=30), "20")]) == []
    assert current_reverts([incident], [_controller_write(NOW + timedelta(seconds=30), "200")]) == []


def test_the_stand_in_controller_reverts_a_real_execution_and_the_alert_input_follows(observed):
    platform, instrumented, _spans, client = observed
    record = run_scenario(platform.incidents, platform.remediation, "corrected/A", OPERATOR)

    client.post("/api/platform/controller-standin/reconcile",
                json={"actor": OPERATOR, "incident_id": record.incident_id, "controller": "argocd-standin"})
    reverted = _metric(client, "chabagan_controller_reverted_actions", "argocd-standin")
    client.post("/api/platform/controller-standin/reconcile",
                json={"actor": OPERATOR, "incident_id": record.incident_id, "controller": "argocd-standin", "desired": "fixed_in_git"})
    instrumented.watch._short = type(instrumented.watch._short)(0)  # read again now, not from the 2-second cache

    assert reverted == len(record.execution["after"])
    assert _metric(client, "chabagan_controller_reverted_actions", "argocd-standin") == 0


def _metric(client, name: str, contains: str) -> float:
    line = next(line for line in client.get("/metrics").text.splitlines() if line.startswith(name + "{") and contains in line)
    return float(line.rsplit(" ", 1)[1])


# ---- the dashboard reads the same evaluators ----


def test_the_dashboard_shows_the_observe_stage_figures_and_the_window_after_the_fix(observed, config_path):
    platform, _instrumented, _spans, client = observed
    platform.incidents.replay("corrected/A", OPERATOR)
    expected = observe(platform.store.get_dataset("corrected/A"), load_slo_config(config_path), platform.store).services[0]

    (service,) = client.get("/api/platform/dashboard").json()["services"]

    assert service["measured"] == "replay" and service["page_firing"]
    assert service["error_rate"] == expected.indicator.error_rate
    assert service["burn_rate"] == expected.burn_rate
    assert service["budget_remaining"] == expected.budget.remaining_fraction
    assert service["request_rate"] == expected.budget.requests_per_second
    assert [tier["long_burn"] for tier in service["tiers"]] == [result.long.burn_rate for result in expected.tiers]


def test_after_a_verified_fix_the_service_is_read_on_the_window_after_it(observed):
    platform, instrumented, _spans, _client = observed

    record = run_scenario(platform.incidents, platform.remediation, "corrected/A", OPERATOR)

    (reading,) = instrumented.watch.readings()
    assert record.verification["recovered"] and reading.watched.measured == "after fix 1"
    assert reading.burn_rate == record.verification["burn_rate"] and not any(tier.fires for tier in reading.page_tiers)


def test_a_counter_dataset_is_read_as_the_r8_evaluator_reads_it(fresh_database):
    contents = read_advanced(FIXTURES_DIR, "advanced", "I")
    SqliteMetricsStore(fresh_database).replace_dataset(contents)
    SqliteEvidenceStore(fresh_database).replace_evidence(contents)
    settings = _settings(fresh_database, shipped_config("slo.yaml"))
    platform = build_platform(settings)
    instrumented = instrument(platform, None, settings, _config(), Exporters(), _backends())
    (decision,) = platform.incidents.replay(contents.dataset.id, OPERATOR)
    report = observe_counters(contents.dataset, load_slo_config(shipped_config("slo.yaml")), platform.store)

    readings = instrumented.watch.readings()

    assert decision.opened and readings
    for reading in readings:
        result = next(item for item in report.results if reading.sli == item.sli_id + (f" · {item.label}" if item.label else ""))
        assert reading.error_rate == result.error_rate and reading.budget_remaining == max(0.0, 1 - result.budget_consumed)
        assert [tier.long_burn for tier in reading.tiers] == [result.burn_now[f"tier {tier.tier}"] for tier in reading.tiers]


# ---- the alert rules and the degraded label ----


def test_the_alert_rules_read_only_metrics_the_platform_exports(observed):
    platform, _instrumented, _spans, client = observed
    record = run_scenario(platform.incidents, platform.remediation, "corrected/A", OPERATOR)
    client.post("/api/platform/controller-standin/reconcile",
                json={"actor": OPERATOR, "incident_id": record.incident_id, "controller": "argocd-standin"})
    exported = {re.split(r"[{ ]", line)[0] for line in client.get("/metrics").text.splitlines() if line and not line.startswith("#")}

    rules = [rule for group in yaml.safe_load(RULES_FILE.read_text(encoding="utf-8"))["groups"] for rule in group["rules"]]
    used = {name for rule in rules for name in re.findall(r"\bchabagan_[a-z_]+", rule["expr"])}

    assert used and used <= exported
    for rule in rules:
        if "alert" in rule:
            assert {"condition", "window", "recovery"} <= set(rule["annotations"])


def test_the_thresholds_on_metrics_come_from_the_config(observed):
    _platform, instrumented, _spans, client = observed
    alerts = instrumented.watch.config.alerts

    assert _metric(client, "chabagan_alert_threshold_seconds", 'alert="worker_stall"') == alerts.worker_stall_seconds
    assert _metric(client, "chabagan_alert_threshold_seconds", 'alert="queue_age"') == alerts.queue_age_seconds


def test_a_backend_or_the_model_that_is_down_is_named_with_what_still_works():
    probes = [Probe("collector", False, "did not answer", 0), Probe("prometheus", True, "200", 0)]
    model = {"down": True, "last_error": "ReasoningUnavailable"}
    alerts = {"reachable": True, "rules": [{"name": "PlatformWatchdog", "state": "firing"}]}
    export = {"traces": {"failing": True, "last_error": "refused", "items_dropped": 4}}

    found = {item["component"]: item for item in _degraded(probes, model, alerts, export)}

    assert set(found) == {"collector", "traces export", "model"}
    assert "rules" in found["model"]["effect"] and "4 traces items dropped" in found["traces export"]["effect"]


def test_a_missing_watchdog_says_the_alert_path_is_broken():
    alerts = {"reachable": True, "rules": [{"name": "PlatformWatchdog", "state": "inactive"}]}

    found = _degraded([], {"down": False}, alerts, {})

    assert [item["component"] for item in found] == ["alert path"]


def test_the_dashboard_names_a_down_collector(fresh_database, config_path):
    settings = _settings(fresh_database, config_path)
    platform = build_platform(settings)
    app = FastAPI()
    instrumented = instrument(platform, app, settings, _config(), Exporters(), _backends(down={"collector"}))
    app.include_router(platform_router(platform, instrumented))

    body = TestClient(app).get("/api/platform/dashboard").json()

    assert [item["component"] for item in body["degraded"]] == ["collector"]
    assert next(item for item in body["dependencies"] if item["name"] == "collector")["up"] is False
