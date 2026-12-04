"""Steps 23 and 24: telemetry read by query from Prometheus, Loki and Tempo (R7, R9), checked without a running stack."""
import base64
import json

import httpx
import pytest

from chabagan.adapters.advanced_fixtures import ADVANCED, read_advanced
from chabagan.adapters.live_telemetry import LiveSettings, LiveTelemetry, selector
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.core.model import LogLine, TraceSpan
from chabagan.core.telemetry_checks import FAULT, GAP, OK, join_checks, normalise_service, pipeline_checks

from conftest import FIXTURES_DIR

DATASET = "advanced/I"
SETTINGS = LiveSettings("live", "http://prom", "http://loki", "http://tempo", "http://collector", cache_seconds=0,
                        max_queries_per_minute=1000, breaker_failures=1, breaker_open_seconds=60)


@pytest.fixture
def stored(tmp_path):
    database = tmp_path / "live.db"
    contents = read_advanced(FIXTURES_DIR, ADVANCED, "I")
    SqliteMetricsStore(database).replace_dataset(contents)
    SqliteEvidenceStore(database).replace_evidence(contents)
    return SqliteMetricsStore(database), SqliteEvidenceStore(database), contents


def _backends(contents, down=()):
    """Fake Prometheus, Loki and Tempo answering from the fixture, in each backend's own format."""
    start = contents.dataset.window_start.timestamp()

    def answer(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host in down:
            raise httpx.ConnectError("down", request=request)
        if host == "prom":
            result = [{"metric": {"__name__": series.name, **series.labels, "scenario": DATASET},
                       "values": [[start + index * 60, str(value)] for index, value in enumerate(series.values) if value is not None]}
                      for series in contents.counter_series]
            return httpx.Response(200, json={"data": {"result": result}})
        if host == "loki":
            streams = [{"stream": {"service_name": line.service, "severity_text": line.level, "trace_id": line.trace_id},
                        "values": [[str(int(line.timestamp.timestamp() * 1e9)), line.message]]} for line in contents.log_lines]
            return httpx.Response(200, json={"data": {"result": streams * 2}})  # every line twice: an outage resend
        if request.url.path == "/api/search":
            return httpx.Response(200, json={"traces": [{"traceID": trace} for trace in {span.trace_id for span in contents.trace_spans}]})
        trace_id = request.url.path.rsplit("/", 1)[1]
        spans = [_tempo_span(span) for span in contents.trace_spans if span.trace_id == trace_id]
        return httpx.Response(200, json={"batches": [{"resource": {"attributes": []}, "scopeSpans": [{"scope": {}, "spans": spans}]}]})

    return httpx.MockTransport(answer)


def _tempo_span(span: TraceSpan) -> dict:
    """A span as Tempo returns it: protobuf JSON, so base64 ids and enum names."""
    encoded = {"traceId": base64.b64encode(bytes.fromhex(span.trace_id)).decode(), "spanId": base64.b64encode(bytes.fromhex(span.span_id)).decode(),
               "kind": f"SPAN_KIND_{span.span_kind}", "startTimeUnixNano": "0", "endTimeUnixNano": "1000000",
               "attributes": [{"key": "service.name", "value": {"stringValue": span.service}}],
               "status": {"code": "STATUS_CODE_ERROR"} if span.failed else {}}
    if span.parent_span_id:
        encoded["parentSpanId"] = base64.b64encode(bytes.fromhex(span.parent_span_id)).decode()
    return encoded


def test_counters_from_prometheus_match_the_fixture_with_their_gaps(stored):
    metrics, evidence, contents = stored
    live = LiveTelemetry(metrics, evidence, SETTINGS, _backends(contents))

    got = {(series.name, tuple(sorted(series.labels.items()))): (series.kind, series.values) for series in live.counter_series(DATASET)}
    want = {(series.name, tuple(sorted(series.labels.items()))): (series.kind if series.kind == "counter" else "counter", series.values)
            for series in contents.counter_series}

    assert {key: value[1] for key, value in got.items()} == {key: value[1] for key, value in want.items()}
    assert any(None in values for _kind, values in got.values())  # a scrape gap stays a gap
    assert all(series.id == selector(series.name, series.labels) for series in live.counter_series(DATASET))


def test_spans_from_tempo_are_translated_and_logs_resent_after_an_outage_count_once(stored):
    metrics, evidence, contents = stored
    live = LiveTelemetry(metrics, evidence, SETTINGS, _backends(contents))

    spans, logs = live.trace_spans(DATASET), live.log_lines(DATASET)

    assert {span.span_id for span in spans} == {span.span_id for span in contents.trace_spans}
    assert {(span.span_id, span.span_kind, span.parent_span_id) for span in spans} == {
        (span.span_id, span.span_kind, span.parent_span_id) for span in contents.trace_spans}
    assert len(logs) == len(contents.log_lines) and live.duplicates[("logs", DATASET)] == len(contents.log_lines)


def test_a_backend_that_is_down_is_answered_by_the_stored_copy_and_labelled(stored):
    metrics, evidence, contents = stored
    live = LiveTelemetry(metrics, evidence, SETTINGS, _backends(contents, down={"loki"}))

    lines = live.log_lines(DATASET)

    assert [line.id for line in lines] == [line.id for line in contents.log_lines]
    assert live.sources[("logs", DATASET)]["source"] == "stored" and "loki" in live.sources[("logs", DATASET)]["reason"]
    assert not live.log.entries[-1]["ok"]


def test_the_platforms_own_query_load_is_bounded(stored):
    metrics, evidence, contents = stored
    tight = LiveSettings(**{**SETTINGS.__dict__, "max_queries_per_minute": 1})
    live = LiveTelemetry(metrics, evidence, tight, _backends(contents))

    live.counter_series(DATASET)
    live.log_lines(DATASET)

    assert live.log.in_last_minute() == 1
    assert "budget" in live.sources[("logs", DATASET)]["reason"]


def test_evidence_links_open_the_real_query(stored):
    metrics, evidence, contents = stored
    live = LiveTelemetry(metrics, evidence, SETTINGS, _backends(contents))
    series = live.counter_series(DATASET)[0]
    span = live.trace_spans(DATASET)[0]

    assert live.link("metric", series.id, DATASET).startswith("http://prom/graph?g0.expr=")
    assert live.link("span", span.span_id, DATASET) == f"http://tempo/api/traces/{span.trace_id}"


# ---- the pure checks ----

def _span(span_id, parent, kind="SERVER", trace="t1", service="ledger-service", **attributes):
    return TraceSpan(span_id, trace, span_id, parent, service, kind, "OK", attributes)


def test_a_lost_traceparent_and_a_split_trace_are_noticed():
    spans = [_span("a", None), _span("b", "a", "CLIENT"), _span("c", None, "CLIENT", trace="t2"), _span("d", "zz", trace="t3")]

    checks = {check.name: check for check in pipeline_checks(spans, exemplar_storage=False, duplicates_dropped=0,
                                                             sampling_replicas=["127.0.0.1:8888", "127.0.0.1:18888"])}

    assert checks["trace propagation"].outcome == FAULT and checks["trace propagation"].records == ("c",)
    assert checks["trace completeness"].outcome == FAULT and checks["trace completeness"].records == ("t3",)
    assert checks["exemplars"].outcome == GAP
    assert checks["tail sampling"].outcome == FAULT and len(checks["tail sampling"].records) == 2
    assert {check.name: check for check in pipeline_checks(spans, True, 0, ["one"])}["tail sampling"].outcome == OK


def test_join_failures_are_reported_as_gaps():
    from datetime import datetime, timezone
    at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    logs = [LogLine("l1", at, "payments-api", "WARN", "x", "t1"), LogLine("l2", at, "payments-api", "WARN", "y", "gone")]

    checks = {check.name: check for check in join_checks([], logs, [_span("a", None)])}

    assert checks["log to trace (trace_id)"].outcome == GAP and checks["log to trace (trace_id)"].records == ("l2",)
    assert checks["x-request-id"].outcome == GAP


def test_envoy_cluster_names_are_normalised_to_the_service():
    assert normalise_service("outbound|8080||ledger-service.payments.svc.cluster.local") == "ledger-service"
    assert normalise_service("payments-api") == "payments-api"
