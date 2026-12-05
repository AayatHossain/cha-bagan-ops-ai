"""HTTP routes for a problem made from a form. An APIRouter; the main app includes it.

    GET  /api/custom-problems/options?base=   what the form can offer for a stored scenario, with starting values
    POST /api/custom-problems                 build the telemetry of the typed change and store it as a new dataset
"""
from datetime import timedelta

from fastapi import APIRouter
from pydantic import BaseModel

from chabagan.adapters.api_json import dataset_to_json
from chabagan.adapters.custom_scenario import (
    CUSTOM,
    POOL_FIELD,
    BaseScenario,
    CustomProblem,
    InvalidProblem,
    build_custom_scenario,
    upstream_choices,
)
from chabagan.core.incidents.errors import InvalidInput, NotFound

REQUEST_COUNTER = "http_requests_total"


class ProblemBody(BaseModel):
    base_dataset: str
    upstream: str
    old_value: int
    new_value: int
    failing_percent: float
    author: str
    message: str
    minutes_ago: int
    self_heal: bool = False
    seed: int = 1


def create_custom_router(store, evidence) -> APIRouter:
    """store and evidence are the platform's stores: the new dataset is saved like a replayed fixture."""
    router = APIRouter()

    def base_scenario(dataset_id: str) -> BaseScenario:
        dataset = store.get_dataset(dataset_id)
        if dataset is None:
            raise NotFound("dataset", dataset_id, "List the stored datasets with GET /api/datasets.")
        counts = store.request_counts(dataset_id)
        if not counts:
            raise InvalidInput(f"{dataset_id} holds no request rows.", "Start from a Part I scenario (A to H): a made-up problem reuses its traffic.")
        caller = max(counts, key=counts.get)
        return BaseScenario(
            dataset=dataset,
            caller=caller,
            requests=store.request_observations(dataset_id, caller, dataset.window_start, dataset.window_end + timedelta(seconds=1)),
            services=store.service_directory(dataset_id),
            edge_labels=_edge_labels(store.metric_series(dataset_id), caller),
        )

    @router.get("/api/custom-problems/options")
    def options(base: str):
        found = base_scenario(base)
        return {
            "base_dataset": base,
            "caller": found.caller,
            "upstreams": upstream_choices(found),
            "starting_values": _starting_values(found, evidence.config_revisions(base)),
        }

    @router.post("/api/custom-problems")
    def create(body: ProblemBody):
        found = base_scenario(body.base_dataset)
        made = [dataset for dataset in store.list_datasets() if dataset.reading == CUSTOM]
        try:
            contents = build_custom_scenario(CustomProblem(**body.model_dump()), found, f"U{len(made) + 1}")
        except InvalidProblem as problem:
            raise InvalidInput(str(problem), "Correct the named field and send the form again.") from problem
        store.replace_dataset(contents)
        evidence.replace_evidence(contents)
        return dataset_to_json(contents.dataset)

    return router


def _edge_labels(series, caller: str) -> dict[str, str]:
    """The labels of the caller's plainest request counter (no rollout or status split), so the new counters match it."""
    counters = [item for item in series if item.name == REQUEST_COUNTER and item.labels.get("service") == caller]
    plainest = min(counters, key=lambda item: len(item.labels), default=None)
    return dict(plainest.labels) if plainest else {"service": caller}


def _starting_values(base: BaseScenario, revisions) -> dict:
    """The form opens on the scenario's own last pool change when it has one, so the first run mirrors it."""
    upstreams = upstream_choices(base)
    pool = [revision for revision in revisions if revision.field == POOL_FIELD and revision.object_name in upstreams]
    last = pool[-1] if pool else None
    return {
        "upstream": last.object_name if last else (upstreams[0] if upstreams else ""),
        "old_value": int(last.previous_value) if last and last.previous_value.isdigit() else 200,
        "new_value": int(last.current_value) if last and last.current_value.isdigit() else 20,
        "failing_percent": 15,
        "author": last.author if last else "",
        "message": last.message if last else "",
        "minutes_ago": 4,
        "self_heal": False,
        "seed": 1,
    }
