"""The platform's own telemetry (statement R13): traces, metrics and logs about itself.

Everything is sent by OTLP over HTTP to the Collector, in the background, and
the metrics are also served on GET /metrics for Prometheus to scrape.

Sending never blocks or breaks the platform: each signal has a bounded queue,
a short timeout and an exporter that counts what it could not send. When the
Collector is down, the platform keeps working, the lost items are counted and
the dashboard says the telemetry is degraded.
"""
import itertools
import os
import socket
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterator

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.logs import SeverityNumber
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor, LogRecordExporter, LogRecordExportResult
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

from chabagan.adapters.self_telemetry_config import SelfTelemetryConfig
from chabagan.core.incidents.errors import CommandRefused

TRACES, METRICS, LOGS = "traces", "metrics", "logs"
DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
METRICS_CONTENT_TYPE = CONTENT_TYPE_LATEST


# ---- Export health: what reached the Collector and what was lost ----


@dataclass
class ExportHealth:
    signal: str
    batches_sent: int = 0
    batches_failed: int = 0
    items_dropped: int = 0
    last_ok_at: float | None = None
    last_failure_at: float | None = None
    last_error: str | None = None

    def sent(self) -> None:
        self.batches_sent += 1
        self.last_ok_at = time.time()

    def failed(self, items: int, error: str) -> None:
        self.batches_failed += 1
        self.items_dropped += items
        self.last_failure_at = time.time()
        self.last_error = error

    @property
    def failing(self) -> bool:
        """The latest attempt failed: the Collector is not taking this signal now."""
        return self.last_failure_at is not None and (self.last_ok_at is None or self.last_failure_at > self.last_ok_at)

    def record(self) -> dict:
        return {key: value for key, value in self.__dict__.items()} | {"failing": self.failing}


def _guarded_export(health: ExportHealth, items: int, send: Callable[[], object], success) -> object:
    """Send one batch; a failure or an exception is counted, never raised into the platform."""
    try:
        result = send()
    except Exception as problem:  # the exporter must never take the platform down
        health.failed(items, f"{type(problem).__name__}: {problem}")
        return None
    if result == success:
        health.sent()
    else:
        health.failed(items, "the Collector did not accept the batch")
    return result


class CountingSpanExporter(SpanExporter):
    def __init__(self, inner: SpanExporter, health: ExportHealth):
        self._inner, self._health = inner, health

    def export(self, spans):
        result = _guarded_export(self._health, len(spans), lambda: self._inner.export(spans), SpanExportResult.SUCCESS)
        return result or SpanExportResult.FAILURE

    def shutdown(self):
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


class CountingLogExporter(LogRecordExporter):
    def __init__(self, inner: LogRecordExporter, health: ExportHealth):
        self._inner, self._health = inner, health

    def export(self, batch):
        result = _guarded_export(self._health, len(batch), lambda: self._inner.export(batch), LogRecordExportResult.SUCCESS)
        return result or LogRecordExportResult.FAILURE

    def shutdown(self):
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return getattr(self._inner, "force_flush", lambda _timeout: True)(timeout_millis)


class CountingMetricExporter(MetricExporter):
    def __init__(self, inner: MetricExporter, health: ExportHealth):
        super().__init__(inner._preferred_temporality, inner._preferred_aggregation)
        self._inner, self._health = inner, health

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs):
        points = sum(len(metric.data.data_points) for resource in metrics_data.resource_metrics
                     for scope in resource.scope_metrics for metric in scope.metrics)
        send = lambda: self._inner.export(metrics_data, timeout_millis=timeout_millis, **kwargs)  # noqa: E731
        return _guarded_export(self._health, points, send, MetricExportResult.SUCCESS) or MetricExportResult.FAILURE

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return self._inner.force_flush(timeout_millis)

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        self._inner.shutdown(timeout_millis=timeout_millis, **kwargs)


# ---- The platform's own API traffic, kept in memory for the dashboard ----


class OwnTraffic:
    """Every API request of this instance in a rolling window: rate, latency percentiles, errors and concurrency."""

    def __init__(self, window_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.window_seconds = window_seconds
        self._clock = clock
        self._started = clock()
        self._requests: deque[tuple[float, float, int]] = deque()  # (when, seconds taken, status)
        self._in_flight = 0
        self._peaks: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    @contextmanager
    def one_request(self) -> Iterator[None]:
        with self._lock:
            self._in_flight += 1
            self._peaks.append((self._clock(), self._in_flight))
        try:
            yield
        finally:
            with self._lock:
                self._in_flight -= 1

    def record(self, seconds: float, status: int) -> None:
        with self._lock:
            self._requests.append((self._clock(), seconds, status))
            self._prune()

    def summary(self, latency_seconds: float) -> dict:
        with self._lock:
            self._prune()
            durations = sorted(seconds for _when, seconds, _status in self._requests)
            errors = sum(1 for _when, _seconds, status in self._requests if status >= 500)
            peak = max((count for _when, count in self._peaks), default=0)
        span = max(1.0, min(self.window_seconds, self._clock() - self._started))
        total = len(durations)
        return {
            "route": "every API route of this instance",
            "method": "timed in-process by the HTTP middleware, from the first byte in to the last byte out",
            "window_seconds": self.window_seconds,
            "requests": total,
            "request_rate_per_second": total / span,
            "error_ratio": errors / total if total else 0.0,
            "p50_seconds": _percentile(durations, 0.50),
            "p95_seconds": _percentile(durations, 0.95),
            "fast_ratio": sum(1 for seconds in durations if seconds <= latency_seconds) / total if total else 1.0,
            "peak_concurrency": peak,
        }

    def _prune(self) -> None:
        oldest = self._clock() - self.window_seconds
        while self._requests and self._requests[0][0] < oldest:
            self._requests.popleft()
        while self._peaks and self._peaks[0][0] < oldest:
            self._peaks.popleft()


def _percentile(ordered: list[float], share: float) -> float | None:
    if not ordered:
        return None
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


# ---- The model's state, for the degraded label ----


@dataclass
class ModelState:
    adapter: str = "unknown"  # llm, rules or fault: what config/agent.yaml asks for
    calls: int = 0
    failures: int = 0
    last_outcome: str | None = None  # ok or failed
    last_at: float | None = None
    last_error: str | None = None

    def called(self, adapter: str, ok: bool, error: str | None = None) -> None:
        self.adapter, self.calls, self.last_at = adapter, self.calls + 1, time.time()
        self.last_outcome = "ok" if ok else "failed"
        if not ok:
            self.failures += 1
            self.last_error = error

    @property
    def down(self) -> bool:
        return self.last_outcome == "failed"

    def record(self) -> dict:
        return {**self.__dict__, "down": self.down}


# ---- The telemetry itself ----


@dataclass
class Exporters:
    """Where each signal goes. Tests pass fakes; None sends nothing for that signal."""

    spans: SpanExporter | None = None
    metrics: MetricExporter | None = None
    logs: LogRecordExporter | None = None


def otlp_exporters(config: SelfTelemetryConfig) -> Exporters:
    timeout = config.export_timeout_seconds
    return Exporters(
        spans=OTLPSpanExporter(endpoint=f"{config.otlp_http}/v1/traces", timeout=timeout),
        metrics=OTLPMetricExporter(endpoint=f"{config.otlp_http}/v1/metrics", timeout=timeout),
        logs=OTLPLogExporter(endpoint=f"{config.otlp_http}/v1/logs", timeout=timeout),
    )


class SelfTelemetry:
    """Spans, metrics and logs of one platform process. Also the core's StageTracer."""

    _numbers = itertools.count(1)

    def __init__(self, config: SelfTelemetryConfig, exporters: Exporters | None = None, instance: str | None = None):
        self.config = config
        self.name = config.service_name
        self.instance = instance or f"{socket.gethostname()}:{os.getpid()}:{next(self._numbers)}"
        self.health = {signal: ExportHealth(signal) for signal in (TRACES, METRICS, LOGS)}
        self.model = ModelState()
        self.traffic = OwnTraffic(config.slo.window_seconds)
        self.started_at = time.time()
        exporters = exporters if exporters is not None else (otlp_exporters(config) if config.enabled else Exporters())
        resource = Resource.create({"service.name": self.name, "service.instance.id": self.instance})
        self._registry = CollectorRegistry()
        self._tracing = self._tracer_provider(resource, exporters.spans)
        self._metering = self._meter_provider(resource, exporters.metrics)
        self._logging = self._logger_provider(resource, exporters.logs)
        self.tracer = self._tracing.get_tracer("chabagan.self")
        self.meter = self._metering.get_meter("chabagan.self")
        self._logger = self._logging.get_logger("chabagan.self")
        self._instruments()

    # ---- setup ----

    def _tracer_provider(self, resource: Resource, exporter: SpanExporter | None) -> TracerProvider:
        provider = TracerProvider(resource=resource)
        if exporter is not None:
            provider.add_span_processor(BatchSpanProcessor(
                CountingSpanExporter(exporter, self.health[TRACES]), max_queue_size=self.config.max_queue_size,
                export_timeout_millis=self.config.export_timeout_seconds * 1000))
        return provider

    def _meter_provider(self, resource: Resource, exporter: MetricExporter | None) -> MeterProvider:
        readers = [PrometheusMetricReader(disable_target_info=True, scope_info_enabled=False, registry=self._registry)]
        if exporter is not None:
            readers.append(PeriodicExportingMetricReader(
                CountingMetricExporter(exporter, self.health[METRICS]),
                export_interval_millis=self.config.export_interval_seconds * 1000,
                export_timeout_millis=self.config.export_timeout_seconds * 1000))
        buckets = tuple(sorted({*DURATION_BUCKETS, self.config.slo.latency_seconds}))
        views = [View(instrument_name=name, aggregation=ExplicitBucketHistogramAggregation(buckets))
                 for name in ("chabagan_http_request_duration", "chabagan_stage_duration")]
        return MeterProvider(resource=resource, metric_readers=readers, views=views)

    def _logger_provider(self, resource: Resource, exporter: LogRecordExporter | None) -> LoggerProvider:
        provider = LoggerProvider(resource=resource)
        if exporter is not None:
            provider.add_log_record_processor(BatchLogRecordProcessor(
                CountingLogExporter(exporter, self.health[LOGS]), max_queue_size=self.config.max_queue_size,
                export_timeout_millis=self.config.export_timeout_seconds * 1000))
        return provider

    def _instruments(self) -> None:
        meter = self.meter
        self.http_requests = meter.create_counter("chabagan_http_requests", description="API requests of the platform itself")
        self.http_fast = meter.create_counter("chabagan_http_requests_fast",
                                              description="API requests answered within the own SLO's latency threshold")
        self.http_duration = meter.create_histogram("chabagan_http_request_duration", unit="s", description="API request latency")
        self.stage_duration = meter.create_histogram("chabagan_stage_duration", unit="s", description="Time per pipeline stage")
        self.tool_calls = meter.create_counter("chabagan_tool_calls", description="Agent tool calls")
        self.model_calls = meter.create_counter("chabagan_model_calls", description="Reasoning calls, by adapter and outcome")
        meter.create_observable_counter("chabagan_telemetry_export_failures", [self._export_failures],
                                        description="Batches the Collector did not take")
        meter.create_observable_counter("chabagan_telemetry_dropped", [self._dropped], description="Spans, points or logs lost")
        meter.create_observable_gauge("chabagan_platform_heartbeat_timestamp", [self._heartbeat], unit="s",
                                      description="Wall time of this process at each collection: the dead-man's switch reads it")

    def attributes(self, **extra) -> dict:
        """Every data point names the platform and the instance, whichever path (scrape or Collector) it took."""
        return {"platform": self.name, "platform_instance": self.instance, **{key: str(value) for key, value in extra.items()}}

    def _export_failures(self, _options: CallbackOptions):
        return [Observation(health.batches_failed, self.attributes(signal=signal)) for signal, health in self.health.items()]

    def _dropped(self, _options: CallbackOptions):
        return [Observation(health.items_dropped, self.attributes(signal=signal)) for signal, health in self.health.items()]

    def _heartbeat(self, _options: CallbackOptions):
        return [Observation(time.time(), self.attributes())]

    def gauge(self, name: str, read: Callable[[], list[tuple[float, dict]]], unit: str = "", description: str = "") -> None:
        """An observable gauge read at each collection. A failed read gives no point; it never raises."""
        def callback(_options: CallbackOptions):
            try:
                return [Observation(value, self.attributes(**labels)) for value, labels in read()]
            except Exception as problem:  # a broken reading must not stop the other metrics
                self.log(f"gauge {name} could not be read: {problem}", severity=SeverityNumber.WARN)
                return []
        self.meter.create_observable_gauge(name, [callback], unit=unit, description=description)

    # ---- spans: the StageTracer port, tool calls, model calls ----

    def stage(self, name: str):
        """One pipeline stage: a span, a duration and a log line."""
        return self._timed(f"stage {name}", {"chabagan.stage": name}, lambda seconds, outcome: self._safely(
            lambda: self.stage_duration.record(seconds, self.attributes(stage=name, outcome=outcome))))

    def tool_call(self, tool: str):
        return self._timed(f"tool {tool}", {"chabagan.tool": tool}, lambda _seconds, outcome: self._safely(
            lambda: self.tool_calls.add(1, self.attributes(tool=tool, outcome=outcome))))

    def model_call(self, kind: str, adapter: str):
        """One reasoning call (the Attribute step's or the agent's next step), with the adapter that answered."""
        def done(_seconds, outcome):
            self.model.called(adapter, outcome == "ok", None if outcome == "ok" else outcome)
            self._safely(lambda: self.model_calls.add(1, self.attributes(kind=kind, adapter=adapter, outcome=outcome)))
        return self._timed(f"model {kind}", {"chabagan.model.kind": kind, "chabagan.model.adapter": adapter}, done)

    @contextmanager
    def _timed(self, span_name: str, attributes: dict, finished: Callable[[float, str], None]) -> Iterator["Outcome"]:
        started = time.perf_counter()
        opened = self._open_span(span_name, attributes)
        result, outcome = Outcome(), "interrupted"
        try:
            yield result
            outcome = result.value
        except CommandRefused as refused:
            outcome = "refused"  # a refusal is a correct answer, not a failure of the stage
            self._safely(lambda: opened and opened[0].set_attribute("chabagan.refused", refused.message))
            raise
        except Exception as problem:
            outcome = type(problem).__name__
            self._safely(lambda: opened and _mark_error(opened[0], problem))
            raise
        finally:
            seconds = time.perf_counter() - started
            self._close_span(opened)
            self._safely(lambda: finished(seconds, outcome))
            self.log(f"{span_name} finished in {seconds * 1000:.0f} ms ({outcome})", **attributes, outcome=outcome)

    def _open_span(self, name: str, attributes: dict):
        try:
            span = self.tracer.start_span(name, attributes={**attributes, "platform.instance": self.instance})
            return span, otel_context.attach(trace.set_span_in_context(span))
        except Exception:  # without a span the stage still runs
            return None

    def _close_span(self, opened) -> None:
        if opened is None:
            return
        span, token = opened
        self._safely(lambda: otel_context.detach(token))
        self._safely(span.end)

    # ---- the platform's own API requests ----

    def server_span(self, method: str, path: str):
        """The span of one API request; the stages it runs become its children."""
        return self._timed(f"HTTP {method}", {"http.request.method": method, "url.path": path}, lambda _seconds, _outcome: None)

    def record_request(self, method: str, route: str, status: int, seconds: float) -> None:
        labels = self.attributes(route=route, method=method, status_class=f"{status // 100}xx")
        self._safely(lambda: self.http_requests.add(1, labels))
        self._safely(lambda: self.http_duration.record(seconds, self.attributes(route=route, method=method)))
        if seconds <= self.config.slo.latency_seconds:
            self._safely(lambda: self.http_fast.add(1, labels))
        self.traffic.record(seconds, status)
        if status >= 500:
            self.log(f"{method} {route} answered {status}", severity=SeverityNumber.ERROR, route=route, status=status)

    # ---- logs ----

    def log(self, message: str, severity: SeverityNumber = SeverityNumber.INFO, **attributes) -> None:
        self._safely(lambda: self._logger.emit(
            body=message, severity_number=severity, severity_text=severity.name,
            attributes=self.attributes(**{key.replace(".", "_"): value for key, value in attributes.items()})))

    # ---- reading and closing ----

    def metrics_text(self) -> bytes:
        return generate_latest(self._registry)

    def export_health(self) -> dict:
        return {signal: health.record() for signal, health in self.health.items()}

    def flush(self, timeout_seconds: float = 5) -> None:
        """Send what is queued now (the proof and the tests use it); a failure is counted, never raised."""
        for provider in (self._tracing, self._metering, self._logging):
            self._safely(lambda provider=provider: provider.force_flush(int(timeout_seconds * 1000)))

    def shutdown(self) -> None:
        for provider in (self._tracing, self._metering, self._logging):
            self._safely(provider.shutdown)

    @staticmethod
    def _safely(action: Callable[[], object]) -> None:
        try:
            action()
        except Exception:  # telemetry trouble is counted elsewhere; it never reaches the platform
            pass


@dataclass
class Outcome:
    """How a timed call ended. The caller may set it, for example to "failed" when a tool answered not ok."""

    value: str = "ok"


def _mark_error(span, problem: Exception) -> None:
    span.record_exception(problem)
    span.set_status(Status(StatusCode.ERROR, str(problem)))
