"""Telemetry read by query from the running backends (R7, R9): Prometheus, Loki and Tempo.

Only the three signals come from the backends: counters, log lines and spans. What a
dataset is (its window, its environment, its change history) still comes from the
stored catalog. Everything a backend returns is translated here, at the edge, into the
same records the fixture reader makes, so the rest of the platform cannot tell the two
apart (Anti-Corruption Layer).

Each backend sits behind a circuit breaker. While one is down, or the platform's own
query budget is spent, the stored copy answers and the status says so (degraded).
Data is read for one dataset at a time: every replayed resource carries a `scenario`
attribute with the dataset id (stack/replay.py).
"""
import base64
import hashlib
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
import yaml

from chabagan.adapters.advanced_fixtures import _spans as spans_from_otlp
from chabagan.adapters.circuit_breaker import CircuitBreaker
from chabagan.core.model import CounterSeries, LogLine, TraceSpan

LIVE, FIXTURES = "live", "fixtures"
DATASET_LABEL, GAUGE_LABEL = "scenario", "metric_type"
SPAN_KIND_NUMBERS = {"SPAN_KIND_INTERNAL": 1, "SPAN_KIND_SERVER": 2, "SPAN_KIND_CLIENT": 3, "SPAN_KIND_PRODUCER": 4, "SPAN_KIND_CONSUMER": 5}


@dataclass(frozen=True)
class LiveSettings:
    source: str
    prometheus: str
    loki: str
    tempo: str
    collector_health: str
    timeout_seconds: float = 5
    cache_seconds: float = 30
    max_queries_per_minute: int = 120
    breaker_failures: int = 3
    breaker_open_seconds: float = 30


def load_live_settings(path: Path) -> LiveSettings:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    backends, live = raw.get("backends") or {}, raw.get("live") or {}
    return LiveSettings(
        source=str(raw.get("source", FIXTURES)), prometheus=backends["prometheus"], loki=backends["loki"], tempo=backends["tempo"],
        collector_health=backends["collector_health"], timeout_seconds=float(live.get("timeout_seconds", 5)),
        cache_seconds=float(live.get("cache_seconds", 30)), max_queries_per_minute=int(live.get("max_queries_per_minute", 120)),
        breaker_failures=int(live.get("breaker_failures", 3)), breaker_open_seconds=float(live.get("breaker_open_seconds", 30)),
    )


class BackendDown(Exception):
    pass


@dataclass
class QueryLog:
    """Every query the platform sent, and the per-minute budget that bounds its own load on the backends."""

    per_minute: int
    entries: deque = field(default_factory=lambda: deque(maxlen=500))

    def allow(self) -> bool:
        return self.in_last_minute() < self.per_minute

    def record(self, backend: str, query: str, url: str, ok: bool, seconds: float) -> None:
        self.entries.append({"backend": backend, "query": query, "url": url, "ok": ok, "seconds": round(seconds, 3), "at": time.time()})

    def in_last_minute(self) -> int:
        since = time.time() - 60
        return sum(1 for entry in self.entries if entry["at"] >= since)


class Backend:
    """One HTTP backend: every call is logged, budgeted and guarded by a breaker."""

    def __init__(self, name: str, base_url: str, settings: LiveSettings, log: QueryLog, transport=None):
        self.name, self.base_url, self.log = name, base_url.rstrip("/"), log
        self.breaker = CircuitBreaker(settings.breaker_failures, settings.breaker_open_seconds)
        self.client = httpx.Client(timeout=settings.timeout_seconds, transport=transport)
        self.last_error: str | None = None

    def get(self, path: str, params: dict, query: str) -> dict:
        refusal = self.breaker.refusal()
        if refusal:
            raise BackendDown(f"{self.name} is treated as down: {self.last_error or refusal}")
        if not self.log.allow():
            raise BackendDown(f"the platform's own query budget ({self.log.per_minute} a minute) is spent")
        url = f"{self.base_url}{path}?{urlencode(params)}"
        started = time.monotonic()
        try:
            response = self.client.get(f"{self.base_url}{path}", params=params)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as problem:
            self.last_error = f"{type(problem).__name__}: {problem}"[:200]
            self.breaker.failed()
            self.log.record(self.name, query, url, False, time.monotonic() - started)
            raise BackendDown(f"{self.name}: {self.last_error}") from problem
        self.breaker.succeeded()
        self.last_error = None
        self.log.record(self.name, query, url, True, time.monotonic() - started)
        return body

    def reachable(self, path: str) -> bool:
        try:
            return self.client.get(f"{self.base_url}{path}").status_code == 200
        except httpx.HTTPError:
            return False


class LiveTelemetry:
    """MetricsQuery, LogQuery and TraceQuery over the live backends, with the stored catalog for everything else."""

    def __init__(self, stored_metrics, stored_evidence, settings: LiveSettings, transport=None):
        """transport replaces the network in tests (an httpx.MockTransport)."""
        self.stored, self.evidence, self.settings = stored_metrics, stored_evidence, settings
        self.log = QueryLog(settings.max_queries_per_minute)
        self.prometheus = Backend("prometheus", settings.prometheus, settings, self.log, transport)
        self.loki = Backend("loki", settings.loki, settings, self.log, transport)
        self.tempo = Backend("tempo", settings.tempo, settings, self.log, transport)
        self.collector_url = settings.collector_health
        self._cache: dict[tuple[str, str], tuple[float, object, str]] = {}
        self.sources: dict[tuple[str, str], dict] = {}  # (signal, dataset) -> where the last answer came from, and why
        self.duplicates: dict[tuple[str, str], int] = {}  # records a backend returned twice, dropped before counting
        self.trace_of_span: dict[str, str] = {}

    # ---- the catalog: always the stored copy ----

    def __getattr__(self, name):
        """list_datasets, get_dataset, dataset_context, the change history ... come from the stored catalog."""
        for stored in (self.stored, self.evidence):
            if hasattr(stored, name):
                return getattr(stored, name)
        raise AttributeError(name)

    # ---- the three signals: the backends ----

    def counter_series(self, dataset_id: str) -> list[CounterSeries]:
        return self._read("counters", dataset_id, self._counters_from_prometheus, self.stored.counter_series)

    def log_lines(self, dataset_id: str) -> list[LogLine]:
        return self._read("logs", dataset_id, self._logs_from_loki, self.evidence.log_lines)

    def trace_spans(self, dataset_id: str) -> list[TraceSpan]:
        return self._read("traces", dataset_id, self._spans_from_tempo, self.evidence.trace_spans)

    def _read(self, signal: str, dataset_id: str, live, stored):
        """The backend's answer, cached for a while; the stored copy, labelled, when the backend cannot answer."""
        if not self.stored.counter_series(dataset_id):
            return stored(dataset_id)  # Part I data is not replayed into the backends: it is read as stored
        key = (signal, dataset_id)
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < self.settings.cache_seconds:
            return cached[1]
        try:
            found = live(dataset_id)
            if not found and stored(dataset_id):  # empty in both is an answer; empty only here means not replayed yet
                raise BackendDown(f"the backend holds none of {dataset_id}'s {signal}: not replayed yet "
                                  "(python stack/replay.py), or, for traces, the tail sampler kept none (it keeps errors and 10% of the rest)")
            self.sources[key] = {"source": LIVE, "reason": None, "records": len(found), "at": time.time()}
        except BackendDown as problem:
            found = stored(dataset_id)
            self.sources[key] = {"source": "stored", "reason": str(problem), "records": len(found), "at": time.time()}
        self._cache[key] = (time.monotonic(), found, self.sources[key]["source"])
        return found

    # ---- Prometheus: raw samples, so a scrape gap stays a gap ----

    def _counters_from_prometheus(self, dataset_id: str) -> list[CounterSeries]:
        dataset = self.stored.get_dataset(dataset_id)
        span = int((dataset.window_end - dataset.window_start).total_seconds())
        step = int(self.stored.counter_series(dataset_id)[0].step_seconds)
        # A range-vector query returns the stored samples as they are, with no lookback filling the gaps.
        # A range excludes its own start, so it reaches one step further back to keep the first point.
        query = f'{{{DATASET_LABEL}="{dataset_id}"}}[{span + step}s]'
        body = self.prometheus.get("/api/v1/query", {"query": query, "time": dataset.window_end.timestamp()}, query)
        return sorted((self._series(item, dataset.window_start, span // step, step) for item in body["data"]["result"]),
                      key=lambda series: series.id)

    def _series(self, item: dict, start: datetime, points: int, step: int) -> CounterSeries:
        labels = {key: value for key, value in item["metric"].items() if key not in ("__name__", DATASET_LABEL, GAUGE_LABEL)}
        values: list[float | None] = [None] * points
        for stamp, value in item["values"]:
            index = round((float(stamp) - start.timestamp()) / step)
            if 0 <= index < points:
                values[index] = float(value)
        name = item["metric"]["__name__"]
        return CounterSeries(id=selector(name, labels), name=name, labels=labels,
                             kind="gauge" if item["metric"].get(GAUGE_LABEL) == "gauge" else "counter",
                             start=start, step_seconds=step, values=tuple(values))

    # ---- Loki ----

    def _logs_from_loki(self, dataset_id: str) -> list[LogLine]:
        return self.logs_tagged(dataset_id, dataset_id)

    def logs_tagged(self, tag: str, dataset_id: str) -> list[LogLine]:
        """Log lines replayed under one tag, in the dataset's window."""
        dataset = self.stored.get_dataset(dataset_id)
        query = f'{{{DATASET_LABEL}="{tag}"}}'
        body = self.loki.get("/loki/api/v1/query_range", {
            "query": query, "start": _nanos(dataset.window_start), "end": _nanos(dataset.window_end),
            "limit": 5000, "direction": "forward"}, query)
        lines, seen = [], set()
        for stream in body["data"]["result"]:
            for stamp, text in stream["values"]:
                line = _log_line(stream["stream"], stamp, text)
                if line.id in seen:
                    self.duplicates[("logs", dataset_id)] = self.duplicates.get(("logs", dataset_id), 0) + 1
                    continue
                seen.add(line.id)
                lines.append(line)
        return sorted(lines, key=lambda line: line.timestamp)

    # ---- Tempo ----

    def _spans_from_tempo(self, dataset_id: str) -> list[TraceSpan]:
        return self.spans_tagged(dataset_id, dataset_id)

    def spans_tagged(self, tag: str, dataset_id: str) -> list[TraceSpan]:
        """Spans replayed under one tag (normally the dataset id; a fault run uses its own), in the dataset's window."""
        dataset = self.stored.get_dataset(dataset_id)
        query = f'{{resource.{DATASET_LABEL}="{tag}"}}'
        trace_ids = set()
        # Tempo dates a saved block by when it arrived, not by its spans' own times, so the search runs from the
        # dataset's start up to now. A search with no range adds what is still in memory.
        for window in ({"start": int(dataset.window_start.timestamp()), "end": int(time.time())}, {}):
            body = self.tempo.get("/api/search", {"q": query, "limit": 1000, "spss": 1, **window}, query)
            trace_ids |= {trace["traceID"] for trace in body.get("traces", [])}
        spans, seen = [], set()
        for trace_id in sorted(trace_ids):
            body = self.tempo.get(f"/api/traces/{trace_id}", {}, f"trace {trace_id}")
            for span in spans_from_otlp({"resourceSpans": [_hex_ids(batch) for batch in body.get("batches", [])]}):
                if span.span_id in seen:
                    self.duplicates[("traces", dataset_id)] = self.duplicates.get(("traces", dataset_id), 0) + 1
                    continue
                seen.add(span.span_id)
                self.trace_of_span[span.span_id] = span.trace_id
                spans.append(span)
        return spans

    # ---- status and links ----

    def status(self) -> dict:
        backends = {
            "collector": _reachable(self.collector_url),
            "prometheus": self.prometheus.reachable("/-/ready"),
            "loki": self.loki.reachable("/ready"),
            "tempo": self.tempo.reachable("/ready"),
        }
        return {"source": LIVE, "backends": backends, "query_budget": {"per_minute": self.log.per_minute, "used": self.log.in_last_minute()}}

    def exemplar_storage(self) -> bool | None:
        """Whether Prometheus keeps exemplars at all; without them a metric point cannot be joined to its trace."""
        try:
            flags = self.prometheus.get("/api/v1/status/flags", {}, "status/flags")["data"]
        except BackendDown:
            return None
        return "exemplar-storage" in (flags.get("enable-feature") or "")

    def tail_sampling_replicas(self) -> list[str] | None:
        """The Collectors that judged traces in the last 15 minutes. More than one, without trace-id routing, splits traces."""
        # A Collector that judged traces in the window; one started within it counts from its first value,
        # which increase() leaves out.
        judged = "otelcol_processor_tail_sampling_global_count_traces_sampled"
        query = (f"(sum by (instance) (increase({judged}[15m])) > 0) or "
                 f"((sum by (instance) (max_over_time({judged}[15m])) > 0) and on (instance) "
                 f"(max by (instance) (min_over_time(otelcol_process_uptime[15m])) < 900))")
        try:
            body = self.prometheus.get("/api/v1/query", {"query": query}, query)
        except BackendDown:
            return None
        return sorted(item["metric"].get("instance", "?") for item in body["data"]["result"])

    def link(self, kind: str, record_id: str, dataset_id: str) -> str | None:
        """The real query behind one piece of evidence, for a person to open."""
        dataset = self.stored.get_dataset(dataset_id)
        if dataset is None:
            return None
        if kind == "metric" and "{" in record_id:
            return f"{self.prometheus.base_url}/graph?g0.expr={quote(record_id)}&g0.tab=0&g0.range_input=6h&g0.end_input={quote(dataset.window_end.strftime('%Y-%m-%d %H:%M:%S'))}"
        if kind == "log" and record_id.startswith("loki:"):
            stamp = record_id.split(":")[2]
            return f"{self.loki.base_url}/loki/api/v1/query_range?" + urlencode(
                {"query": f'{{{DATASET_LABEL}="{dataset_id}"}}', "start": stamp, "end": str(int(stamp) + 1), "limit": 10})
        if kind == "span" and record_id in self.trace_of_span:
            return f"{self.tempo.base_url}/api/traces/{self.trace_of_span[record_id]}"
        return None


def selector(name: str, labels: dict) -> str:
    """A series' id is the PromQL selector that finds it, so the id itself is the query."""
    return name + "{" + ",".join(f'{key}="{value}"' for key, value in sorted(labels.items())) + "}"


def _log_line(stream: dict, stamp: str, text: str) -> LogLine:
    service = stream.get("service_name") or stream.get("Service_Name") or "unknown"
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return LogLine(
        id=f"loki:{service}:{stamp}:{digest}",
        timestamp=datetime.fromtimestamp(int(stamp) / 1e9, tz=timezone.utc),
        service=service,
        level=stream.get("severity_text", "INFO"),
        message=text,
        trace_id=stream.get("trace_id") or None,
        response_flags=stream.get("response_flags"),
        upstream_cluster=stream.get("upstream_cluster"),
    )


def _hex_ids(batch: dict) -> dict:
    """Tempo answers in protobuf JSON: base64 ids and enum names. Put them back in the OTLP/JSON shape the reader knows."""
    for scope in batch.get("scopeSpans", []):
        for span in scope.get("spans", []):
            for key in ("traceId", "spanId", "parentSpanId"):
                if span.get(key):
                    span[key] = base64.b64decode(span[key]).hex()
            span["kind"] = SPAN_KIND_NUMBERS.get(span.get("kind"), span.get("kind"))
            if (span.get("status") or {}).get("code") == "STATUS_CODE_ERROR":
                span["status"]["code"] = 2
    return batch


def _nanos(moment: datetime) -> str:
    return str(int(moment.timestamp()) * 1_000_000_000)


def _reachable(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code == 200
    except httpx.HTTPError:
        return False
