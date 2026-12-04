"""Liveness and readiness of one API instance (statement R17).

    GET /api/health   liveness: the process answers. Cheap; 200 whenever it answers.
    GET /api/ready    readiness: 200 when the dependencies are fine (or only degraded),
                      503 with the failing checks named when they are not.

Several instances share one database, so each instance reports the same
shared state (database, worker, queue) plus its own (its model breaker).
"""
import os
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from chabagan.adapters.serving_config import load_serving_config
from chabagan.adapters.sqlite_readiness import probe_database
from chabagan.core.serving.readiness import DependencyState, Readiness, assess_readiness
from chabagan.settings import Settings, shipped_config


def create_health_router(platform, settings: Settings, config_path: Path | None = None) -> APIRouter:
    """platform is the composition root's Platform (chabagan.wiring)."""
    router = APIRouter()
    config_path = config_path or shipped_config("serving.yaml")
    instance = os.environ.get("CHABAGAN_INSTANCE") or f"pid-{os.getpid()}"  # set by stack/serve.py

    @router.get("/api/health")
    def health():
        """Liveness. It reads only the platform's own database, so it answers while a monitored service is down."""
        try:
            queue, database = platform.audit.queue_state(), "ok"
        except Exception as problem:  # liveness must answer even when the database does not
            queue, database = {"waiting": None, "unreadable": str(problem)}, "unreachable"
        return {"status": "ok", "instance": instance, "database": database, "queue": queue, "inline_worker": settings.inline_worker}

    @router.get("/api/ready")
    def ready():
        config = load_serving_config(config_path)
        state = _observe_dependencies(platform, settings, config.database_timeout_seconds)
        readiness = assess_readiness(state, config.limits, platform.incidents.clock.now())
        return JSONResponse(status_code=200 if readiness.ready else 503, content=_readiness_to_json(readiness, instance))

    return router


def _observe_dependencies(platform, settings: Settings, database_timeout_seconds: float) -> DependencyState:
    breaker_refusal = _model_breaker_refusal(platform)
    problem = probe_database(settings.database_path, database_timeout_seconds)
    if problem:
        return DependencyState(database_problem=problem, inline_worker=settings.inline_worker, model_breaker_refusal=breaker_refusal)
    queue = platform.audit.queue_state()
    return DependencyState(
        database_problem=None,
        waiting_actions=queue["waiting"],
        oldest_waiting_since=_time(queue["oldest_waiting_since"]),
        worker_last_seen=_time(queue["worker_last_seen"]),
        inline_worker=settings.inline_worker,
        model_breaker_refusal=breaker_refusal,
    )


def _model_breaker_refusal(platform) -> str | None:
    reasoner = platform.reasoner()
    refusal = getattr(reasoner, "refusal", None)  # only a reasoner behind a circuit breaker has one
    return refusal() if refusal else None


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _readiness_to_json(readiness: Readiness, instance: str) -> dict:
    return {
        "status": readiness.status,
        "instance": instance,
        "problems": readiness.problems(),
        "checks": [{"name": check.name, "state": check.state, "detail": check.detail} for check in readiness.checks],
    }
