"""Step 27: contract tests. Every adapter of a port passes the same checks (statement Section 19).

A port is the core's promise about the outside world; each adapter behind it must keep
that promise in the same way, or swapping one for the other by config would change what
the platform decides.
"""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from chabagan.adapters.advanced_fixtures import ADVANCED, read_advanced
from chabagan.adapters.fault_reasoner import FaultReasoner
from chabagan.adapters.fixtures import read_scenario
from chabagan.adapters.gitops_cluster import GitOpsCluster
from chabagan.adapters.live_telemetry import LiveTelemetry
from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.system_clock import SystemClock
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.attribution.reasoning import ReasoningResult, ReasoningUnavailable
from chabagan.core.attribution.rule_reasoner import RuleReasoner
from chabagan.core.incidents import history as h
from chabagan.core.incidents.errors import ConcurrentChange, NotFound
from chabagan.core.incidents.history import HistoryEvent
from chabagan.settings import PROJECT_ROOT, shipped_config

from conftest import FIXTURES_DIR
from fakes import FixedClock
from incident_setup import SRE, WALL_START, incident_service
from test_live_telemetry import SETTINGS, _backends
from test_reasoning_adapters import ScriptedModel, config, packet, reasoner_over  # noqa: F401 - pytest fixtures

COUNTERS = "advanced/I"
REQUESTS = "corrected/A"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "contracts.db"
    for contents in (read_advanced(FIXTURES_DIR, ADVANCED, "I"), read_scenario(FIXTURES_DIR, "corrected", "A")):
        SqliteMetricsStore(path).replace_dataset(contents)
        SqliteEvidenceStore(path).replace_evidence(contents)
    return path


# ---- MetricsQuery, LogQuery, TraceQuery: the stored files and the live backends ----

def _telemetry_adapters(database):
    metrics, evidence = SqliteMetricsStore(database), SqliteEvidenceStore(database)
    live = LiveTelemetry(metrics, evidence, SETTINGS, _backends(read_advanced(FIXTURES_DIR, ADVANCED, "I")))
    return {"stored": (metrics, evidence, evidence), "live": (live, live, live)}


@pytest.mark.parametrize("adapter", ["stored", "live"])
def test_telemetry_ports_give_the_same_records_and_nothing_for_an_unknown_dataset(adapter, database):
    metrics, logs, traces = _telemetry_adapters(database)[adapter]
    reference = read_advanced(FIXTURES_DIR, ADVANCED, "I")

    values = sorted(series.values for series in metrics.counter_series(COUNTERS))
    assert values == sorted(series.values for series in reference.counter_series)
    lines = logs.log_lines(COUNTERS)
    assert [line.message for line in lines] == [line.message for line in sorted(reference.log_lines, key=lambda line: line.timestamp)]
    assert len({line.id for line in lines}) == len(lines)
    assert {span.span_id for span in traces.trace_spans(COUNTERS)} == {span.span_id for span in reference.trace_spans}
    assert metrics.counter_series("advanced/none") == [] and logs.log_lines("advanced/none") == []
    assert metrics.get_dataset(REQUESTS).id == REQUESTS  # the catalog answers the same through either adapter


# ---- ChangeEvent ----

def test_change_events_come_in_time_order_and_unknown_datasets_have_none(database):
    changes = SqliteEvidenceStore(database)

    found = changes.change_records(COUNTERS)
    assert found and [item.at for item in found] == sorted(item.at for item in found)
    assert changes.config_revisions(REQUESTS) and changes.change_records("advanced/none") == []


# ---- Remediation: the simulated cluster and the same cluster through Git ----

def _remediation_adapters(database):
    cluster = SimulatedCluster(database)
    return {"simulated": cluster, "git": GitOpsCluster(cluster, database.parent / "git", SqliteEvidenceStore(database).config_revisions)}


@pytest.mark.parametrize("adapter", ["simulated", "git"])
def test_remediation_reads_back_what_it_set_and_knows_nothing_it_never_set(adapter, database):
    port = _remediation_adapters(database)[adapter]
    revision = SqliteEvidenceStore(database).config_revisions(REQUESTS)[0]
    target = f"{revision.object_kind}/{revision.object_name}"

    assert port.current_value(REQUESTS, target, "a field nobody set") is None
    port.set_value(REQUESTS, target, revision.field, "321")
    port.set_value(REQUESTS, target, revision.field, "321")  # the same value twice is still one state
    assert port.current_value(REQUESTS, target, revision.field) == "321"


# ---- Reasoning: rules, a model (scripted over HTTP), and the replay of faulty outputs ----

def _reasoners(tmp_path):
    return {
        "rules": RuleReasoner(),
        "model": reasoner_over(ScriptedModel(), tmp_path),
        "model down": reasoner_over(ScriptedModel(error=httpx.ConnectError("down")), tmp_path),
        "fault": FaultReasoner(PROJECT_ROOT / "fixtures" / "agentic" / "llm-faults.json"),
    }


@pytest.mark.parametrize("adapter", ["rules", "model", "model down", "fault"])
def test_reasoning_either_proposes_or_says_it_cannot_and_never_fails_another_way(adapter, packet, tmp_path):
    reasoner = _reasoners(tmp_path)[adapter]
    try:
        result = reasoner.propose_attribution(packet)
    except ReasoningUnavailable:
        assert adapter != "rules"  # the rules are the fallback: they always answer
        return
    assert isinstance(result, ReasoningResult) and result.trace is not None


# ---- Clock ----

@pytest.mark.parametrize("clock", [SystemClock(), FixedClock(WALL_START)], ids=["system", "fixed"])
def test_a_clock_tells_timezone_aware_utc_time(clock):
    now = clock.now()
    assert now.tzinfo is not None and now.utcoffset() == timedelta(0)


# ---- AuditStore and Notification ----

def _event(incident_id: str, event_type: str = h.INCIDENT_DETECTED) -> HistoryEvent:
    return HistoryEvent(incident_id, incident_id, event_type, SRE, "sre_on_call", datetime(2026, 12, 2, tzinfo=timezone.utc), "test",
                        data={"notify": "page", "title": "Connection pool overflow"})


def test_the_audit_store_appends_in_order_and_refuses_a_stale_writer(database):
    store = SqliteAuditStore(database)
    incident = store.new_incident_id()

    store.append([_event(incident)], expected_count=0)
    store.append([_event(incident, h.INDICATOR_COMPUTED)], expected_count=1)

    assert [event.sequence for event in store.incident_events(incident)] == [1, 2]
    with pytest.raises(ConcurrentChange):
        store.append([_event(incident, h.STATUS_CHANGED)], expected_count=1)  # a writer that read before the second event
    assert len(store.incident_events(incident)) == 2  # nothing was added


def test_the_notifier_keeps_what_it_was_told(database):
    notifier = SqliteNotifier(database)
    before = len(notifier.list())

    notifier.on_events([_event("INC-900")])

    found = notifier.list()
    assert len(found) == before + 1 and any("INC-900" in str(notice.values()) for notice in found)


# ---- IncidentCommand ----

def test_incident_commands_report_unknown_identifiers_instead_of_guessing(database):
    commands = incident_service(database, load_slo_config(shipped_config("slo.yaml")), clock=FixedClock(WALL_START))

    with pytest.raises(NotFound):
        commands.incident("INC-404")
    with pytest.raises(NotFound):
        commands.replay("advanced/none", SRE)
