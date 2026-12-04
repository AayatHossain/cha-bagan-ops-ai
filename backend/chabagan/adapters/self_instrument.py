"""Switches the platform's own telemetry on (statement R13), in one place.

    telemetry = instrument(platform, app, settings)     # the API
    telemetry = instrument(platform, None, settings, watch_gauges=False)   # the separate worker

Nothing in the core imports OpenTelemetry. The core only marks its inner
stages through the StageTracer port; here the commands, the agent's tool calls
and every reasoning call are wrapped from the outside, the HTTP middleware and
GET /metrics are added, and the live readings become metrics.
"""
import time
from dataclasses import dataclass, replace

from fastapi import FastAPI
from fastapi.responses import Response

from chabagan.adapters.agent_config import load_agent_config
from chabagan.adapters.controller_standin import ControllerStandIn
from chabagan.adapters.platform_watch import PlatformWatch
from chabagan.adapters.self_telemetry import METRICS_CONTENT_TYPE, Exporters, SelfTelemetry
from chabagan.adapters.self_telemetry_config import SelfTelemetryConfig, load_self_telemetry_config
from chabagan.settings import Settings

LLM = "llm"

# The platform's commands, each a stage span: (component of the platform, method, stage).
# The core marks observe, attribute, decide, gate and execute itself (core/stage_tracing.py).
STAGE_COMMANDS = (
    ("incidents", "replay", "replay"),
    ("incidents", "review_cause", "cause review"),
    ("incidents", "propose_plan", "plan"),
    ("incidents", "decide_action", "approval"),
    ("incidents", "check_cause_and_symptom", "verify"),
    ("remediation", "request_action", "remediate"),
    ("remediation", "verify", "verify"),
    ("remediation", "close", "close"),
    ("agent", "run", "agent run"),
)


@dataclass(frozen=True)
class Instrumented:
    telemetry: SelfTelemetry
    watch: PlatformWatch


def instrument(platform, app: FastAPI | None, settings: Settings, config: SelfTelemetryConfig | None = None,
               exporters: Exporters | None = None, client=None, watch_gauges: bool = True) -> Instrumented:
    """watch_gauges=False: no live readings as metrics (the separate worker leaves them to the API instances)."""
    config = config or load_self_telemetry_config()
    telemetry = SelfTelemetry(config, exporters)
    standin = ControllerStandIn(settings.database_path, platform.cluster)
    watch = PlatformWatch(platform, settings.slo_config_path, config, standin, lambda: _model_view(telemetry, settings), client)

    platform.incidents.stages = telemetry  # the StageTracer port
    for component, method, stage in STAGE_COMMANDS:
        _wrap(getattr(platform, component), method, lambda stage=stage: telemetry.stage(stage))
    _trace_reasoning(platform, telemetry, settings)
    _trace_agent(platform.agent, telemetry)
    if watch_gauges:
        register_gauges(telemetry, watch)
    if app is not None:
        _add_http_middleware(app, telemetry)
        app.add_api_route("/metrics", lambda: Response(telemetry.metrics_text(), media_type=METRICS_CONTENT_TYPE),
                          include_in_schema=False)
    telemetry.log(f"{telemetry.name} instance {telemetry.instance} started; telemetry export {'on' if config.enabled else 'off'}")
    return Instrumented(telemetry, watch)


def _wrap(target, method: str, timer) -> None:
    """Replace one method of one object with the same method inside a span."""
    original = getattr(target, method)

    def traced(*args, **kwargs):
        with timer():
            return original(*args, **kwargs)

    setattr(target, method, traced)


# ---- reasoning: the Attribute step's model and the agent's next step ----


class TracedReasoning:
    def __init__(self, inner, telemetry: SelfTelemetry, adapter: str):
        self._inner, self._telemetry, self._adapter = inner, telemetry, adapter

    def propose_attribution(self, packet):
        with self._telemetry.model_call("attribution", self._adapter):
            return self._inner.propose_attribution(packet)


class TracedPolicy:
    def __init__(self, inner, telemetry: SelfTelemetry):
        self._inner, self._telemetry = inner, telemetry
        self.name = inner.name

    def next_step(self, view, tools):
        with self._telemetry.model_call("agent step", self.name):
            return self._inner.next_step(view, tools)


def _trace_reasoning(platform, telemetry: SelfTelemetry, settings: Settings) -> None:
    incidents = platform.incidents
    reasoner = incidents.settings.reasoning
    adapter = lambda: load_agent_config(settings.agent_config_path).adapter  # noqa: E731 - read on every call, like the platform
    incidents.settings = replace(incidents.settings, reasoning=lambda: TracedReasoning(reasoner(), telemetry, adapter()))


def _trace_agent(agent, telemetry: SelfTelemetry) -> None:
    policy_for, run_tool = agent.policy_for, agent.toolbox.run
    agent.policy_for = lambda name: TracedPolicy(policy_for(name), telemetry)

    def traced_tool(name, incident, arguments):
        with telemetry.tool_call(name) as outcome:
            result = run_tool(name, incident, arguments)
            outcome.value = "ok" if result.ok else "failed"
            return result

    agent.toolbox.run = traced_tool


def _model_view(telemetry: SelfTelemetry, settings: Settings) -> dict:
    """The model's state for the degraded label: only a configured model can be down; the rules never are."""
    adapter = load_agent_config(settings.agent_config_path).adapter
    state = telemetry.model.record()
    return {**state, "configured": adapter, "in_use": adapter == LLM, "down": adapter == LLM and state["down"]}


# ---- the platform's own API ----


def _add_http_middleware(app: FastAPI, telemetry: SelfTelemetry) -> None:
    @app.middleware("http")
    async def own_requests(request, call_next):
        started, status = time.perf_counter(), 500
        try:
            with telemetry.traffic.one_request(), telemetry.server_span(request.method, request.url.path):
                response = await call_next(request)
                status = response.status_code
                return response
        finally:
            route = request.scope.get("route")
            telemetry.record_request(request.method, getattr(route, "path", "unmatched"), status, time.perf_counter() - started)


# ---- the live readings as metrics: the dashboard's figures and the inputs of the 14B alerts ----


def register_gauges(telemetry: SelfTelemetry, watch: PlatformWatch) -> None:
    gauge = telemetry.gauge
    gauge("chabagan_slo_burn_rate", lambda: _burns(watch), description="Burn rate of each ladder tier's window, per watched service")
    gauge("chabagan_slo_burn_threshold", lambda: _thresholds(watch), description="The burn rate at which each tier fires")
    gauge("chabagan_slo_tier_firing", lambda: _firing(watch), description="1 while the platform's evaluator says the tier fires")
    gauge("chabagan_slo_error_rate", lambda: _per_service(watch, "error_rate"), description="User-visible error rate")
    gauge("chabagan_slo_request_rate", lambda: _per_service(watch, "request_rate"), description="User-visible requests per second")
    gauge("chabagan_slo_budget_remaining", lambda: _per_service(watch, "budget_remaining"), description="Error budget left, 0 to 1")
    gauge("chabagan_slo_excluded_requests", lambda: _excluded(watch), description="Requests each exclusion rule removed")
    gauge("chabagan_worker_heartbeat_age", lambda: [(watch.worker_and_queue()["worker"]["heartbeat_age_seconds"], {})], unit="s",
          description="Seconds since the worker last showed a sign of life")
    gauge("chabagan_action_queue_depth", lambda: [(watch.worker_and_queue()["queue"]["depth"], {})], description="Actions waiting")
    gauge("chabagan_action_queue_oldest_age", lambda: [(watch.worker_and_queue()["queue"]["oldest_age_seconds"], {})], unit="s",
          description="Age of the oldest waiting action")
    gauge("chabagan_actions_run", lambda: [(count, {"outcome": outcome}) for outcome, count in watch.actions()["by_outcome"].items()],
          description="Actions the worker ran, by outcome")
    gauge("chabagan_controller_reverted_actions", lambda: _reverts(watch),
          description="Values the platform applied that a self-healing controller has put back and that are still overwritten")
    gauge("chabagan_controller_reverts_seen", lambda: [(watch.reverts()[1], {})], description="Controller writes that ever undid a platform action")
    gauge("chabagan_alert_threshold", lambda: _alert_thresholds(watch.config), unit="s", description="Thresholds of the 14B alerts")
    gauge("chabagan_self_slo_objective", lambda: [(watch.config.slo.availability, {"slo": "availability"}),
                                                  (watch.config.slo.latency_target, {"slo": "latency"})],
          description="The platform's own SLO targets")
    gauge("chabagan_dependency_up", lambda: _dependencies(watch), description="1 when a backend or the model answers")


def _burns(watch: PlatformWatch) -> list:
    return [
        (burn, {**_service_labels(reading), "tier": tier.tier, "action": tier.action, "window": window, "length": length})
        for reading in watch.readings() for tier in reading.tiers
        for window, burn, length in (("long", tier.long_burn, tier.long_window), ("short", tier.short_burn, tier.short_window))
    ]


def _thresholds(watch: PlatformWatch) -> list:
    return [(tier.factor, {**_service_labels(reading), "tier": tier.tier, "action": tier.action})
            for reading in watch.readings() for tier in reading.tiers]


def _firing(watch: PlatformWatch) -> list:
    return [(1 if tier.fires else 0, {**_service_labels(reading), "tier": tier.tier, "action": tier.action})
            for reading in watch.readings() for tier in reading.tiers]


def _per_service(watch: PlatformWatch, figure: str) -> list:
    return [(getattr(reading, figure), _service_labels(reading)) for reading in watch.readings()]


def _excluded(watch: PlatformWatch) -> list:
    return [(count, {"service": reading.watched.service, "rule": rule}) for reading in watch.readings() for rule, count in reading.excluded]


def _service_labels(reading) -> dict:
    # Only labels that stay the same while the service is watched, so a series is updated in place, never left behind.
    return {"service": reading.watched.service, "sli": reading.sli or ""}


def _reverts(watch: PlatformWatch) -> list:
    """One count per watched service and controller seen, so a cleared revert reads 0 instead of disappearing."""
    current, _seen = watch.reverts()
    services = {reading.watched.service for reading in watch.readings()} | {revert.service for revert in current}
    controllers = {write.writer for write in watch.standin.writes()}
    if not controllers:
        return [(0, {"service": service, "controller": ""}) for service in services] or [(0, {})]
    return [(sum(1 for revert in current if revert.service == service and revert.controller == controller),
             {"service": service, "controller": controller}) for service in services for controller in controllers]


def _alert_thresholds(config: SelfTelemetryConfig) -> list:
    alerts = config.alerts
    return [(alerts.worker_stall_seconds, {"alert": "worker_stall"}), (alerts.queue_age_seconds, {"alert": "queue_age"}),
            (alerts.dead_mans_switch_seconds, {"alert": "dead_mans_switch"}), (config.slo.latency_seconds, {"alert": "own_latency"})]


def _dependencies(watch: PlatformWatch) -> list:
    points = [(1 if probe.up else 0, {"dependency": probe.name}) for probe in watch.probes()]
    model = watch.model()
    if model["in_use"]:
        points.append((0 if model["down"] else 1, {"dependency": "model"}))
    return points
