"""HTTP routes for the live telemetry (R7, R9): where the data comes from, the pipeline checks, the joins and the queries sent."""
from typing import Callable

from fastapi import APIRouter

from chabagan.adapters.live_telemetry import LiveTelemetry
from chabagan.core.telemetry_checks import join_checks, pipeline_checks

STORED = "stored"


def telemetry_router(live: LiveTelemetry | None, telemetry, known_dataset: Callable[[str], object]) -> APIRouter:
    """telemetry is the IncidentService's Telemetry: the same ports every stage reads."""
    router = APIRouter()

    @router.get("/api/telemetry/status")
    def status():
        """Which source answers, whether each backend is up, and how much of the query budget is used."""
        if live is None:
            return {"source": STORED, "backends": {}, "note": "config/telemetry.yaml says source: fixtures"}
        return live.status()

    @router.get("/api/telemetry/checks")
    def checks(dataset: str):
        """R7: what the telemetry says about the pipeline. R9: how well logs, traces and counters join. Plus the queries sent."""
        known_dataset(dataset)
        counters = telemetry.metrics.counter_series(dataset)
        logs, spans = telemetry.logs.log_lines(dataset), telemetry.traces.trace_spans(dataset)
        exemplars = live.exemplar_storage() if live else None
        duplicates = sum(live.duplicates.get((signal, dataset), 0) for signal in ("logs", "traces")) if live else 0
        return {
            "dataset": dataset,
            "sources": _sources(live, dataset),
            "pipeline": [check.record() for check in pipeline_checks(spans, exemplars, duplicates,
                                                                    live.tail_sampling_replicas() if live else None)],
            "joins": [check.record() for check in join_checks(counters, logs, spans)],
            "queries": list(live.log.entries)[-20:] if live else [],
            "counts": {"counter_series": len(counters), "log_lines": len(logs), "spans": len(spans)},
        }

    return router


def _sources(live: LiveTelemetry | None, dataset: str) -> dict:
    if live is None:
        return {signal: {"source": STORED, "reason": "config/telemetry.yaml says source: fixtures"} for signal in ("counters", "logs", "traces")}
    return {signal: live.sources.get((signal, dataset), {"source": "not read yet"}) for signal in ("counters", "logs", "traces")}


def with_links(analysis_json: dict, live: LiveTelemetry | None, dataset: str) -> dict:
    """Every piece of evidence carries the real query behind it, when the data came from the live backends."""
    if live is None:
        return analysis_json
    for item in analysis_json.get("evidence", []):
        item["query_url"] = live.link(item["kind"], item["record_id"], dataset)
    return analysis_json
