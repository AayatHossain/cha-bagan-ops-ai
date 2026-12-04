"""The platform's live dashboard (statement 14B, R13): what it watches, how its own parts are doing, and its alerts.

    GET  /api/platform/dashboard                    every figure of the page, with the degraded labels
    POST /api/platform/controller-standin/reconcile the stand-in self-healing controller reconciles one incident's
                                                    objects (simulated), so alert 3 can be shown firing and clearing
"""
from fastapi import APIRouter
from pydantic import BaseModel

from chabagan.adapters.api_json import timestamp
from chabagan.adapters.controller_standin import desired_state
from chabagan.adapters.self_instrument import Instrumented
from chabagan.core.incidents.errors import InvalidInput
from chabagan.core.roles import REPLAY
from chabagan.core.self_watch.live import ServiceReading

GIT, FIXED_IN_GIT = "git", "fixed_in_git"


class ReconcileBody(BaseModel):
    actor: str
    incident_id: str
    controller: str
    desired: str = GIT  # git: put Git's value back; fixed_in_git: Git now holds the platform's fix


def platform_router(platform, instrumented: Instrumented) -> APIRouter:
    router = APIRouter()
    watch, telemetry = instrumented.watch, instrumented.telemetry

    @router.get("/api/platform/dashboard")
    def dashboard():
        queue = watch.worker_and_queue()
        current, seen = watch.reverts()
        probes, model, alerts = watch.probes(), watch.model(), watch.alerts()
        traffic = telemetry.traffic.summary(watch.config.slo.latency_seconds)
        export = telemetry.export_health()
        return {
            "platform": {"name": telemetry.name, "instance": telemetry.instance},
            "services": [_reading(reading) for reading in watch.readings()],
            "worker": queue["worker"],
            "queue": queue["queue"],
            "actions": watch.actions(),
            "reverts": {"current": [revert.record() for revert in current], "seen": seen},
            "own_traffic": traffic,
            "own_slo": _own_slo(watch.config.slo, traffic),
            "alerts": alerts,
            "dependencies": [probe.__dict__ for probe in probes],
            "model": model,
            "telemetry": export,
            "degraded": _degraded(probes, model, alerts, export),
        }

    @router.post("/api/platform/controller-standin/reconcile")
    def reconcile(body: ReconcileBody):
        """Simulated: a self-healing controller puts Git's value back on the incident's objects that drifted."""
        if body.desired not in (GIT, FIXED_IN_GIT):
            raise InvalidInput("desired must be git or fixed_in_git.", "git puts Git's value back; fixed_in_git applies the fix from Git.")
        roles = platform.incidents.settings.roles()
        roles.require(roles.account(body.actor), REPLAY)
        incident = platform.incidents.incident(body.incident_id)
        revisions = platform.evidence.config_revisions(incident.dataset_id)
        desired = desired_state(revisions, incident.executions, body.desired == FIXED_IN_GIT)
        writes = watch.standin.reconcile(incident.dataset_id, body.controller, desired)
        return {"simulated": True, "writes": [{**write.__dict__, "at": timestamp(write.at)} for write in writes]}

    return router


def _reading(reading: ServiceReading) -> dict:
    watched = reading.watched
    return {
        "service": watched.service,
        "sli": reading.sli,
        "kind": reading.kind,
        "dataset_id": watched.dataset_id,
        "measured": watched.measured,
        "incident_id": watched.incident_id,
        "incident_status": watched.incident_status,
        "request_rate": reading.request_rate,
        "error_rate": reading.error_rate,
        "burn_rate": reading.burn_rate,
        "budget_remaining": reading.budget_remaining,
        "tiers": [tier.__dict__ for tier in reading.tiers],
        "page_firing": any(tier.fires for tier in reading.page_tiers),
        "excluded": [{"rule": rule, "requests": count} for rule, count in reading.excluded],
    }


def _own_slo(slo, traffic: dict) -> dict:
    availability = 1 - traffic["error_ratio"]
    return {
        "availability": {"objective": slo.availability, "measured": availability, "met": availability >= slo.availability},
        "latency": {"objective": slo.latency_target, "threshold_seconds": slo.latency_seconds, "measured": traffic["fast_ratio"],
                    "met": traffic["fast_ratio"] >= slo.latency_target},
        "window_seconds": slo.window_seconds,
    }


def _degraded(probes, model: dict, alerts: dict, export: dict) -> list[dict]:
    """Every part that is down, with what still works. An empty list means nothing is degraded."""
    found = [
        {"component": probe.name, "why": probe.detail,
         "effect": _EFFECTS.get(probe.name, "the platform keeps working without it")}
        for probe in probes if not probe.up
    ]
    for signal, health in export.items():
        if health["failing"]:
            found.append({"component": f"{signal} export", "why": health["last_error"] or "the Collector refused the batch",
                          "effect": f"{health['items_dropped']} {signal} items dropped so far and counted; the platform keeps working"})
    if model["down"]:
        found.append({"component": "model", "why": model["last_error"] or "the last model call failed",
                      "effect": "the rules read the evidence; findings wait for a person to review"})
    if alerts["reachable"] and not any(rule["name"] == "PlatformWatchdog" and rule["state"] == "firing" for rule in alerts["rules"]):
        found.append({"component": "alert path", "why": "the Watchdog alert is not firing",
                      "effect": "Prometheus is not evaluating stack/rules/platform.yml: alerts below cannot be trusted"})
    return found


_EFFECTS = {
    "collector": "the platform's own traces, metrics and logs are not delivered; they are dropped and counted, and /metrics still answers",
    "prometheus": "the alerts' state is unknown; the figures on this page still come from the platform's own store",
    "loki": "the platform's own logs are not stored",
    "tempo": "the platform's own traces are not stored",
}
