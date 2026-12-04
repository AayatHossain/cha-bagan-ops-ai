"""HTTP API. Turns web requests into calls on the domain core.

Run it with:  uvicorn chabagan.adapters.api:app --port 8000
"""
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from chabagan.adapters.agent_config import AgentConfig, load_agent_config
from chabagan.adapters.api_json import config_to_json, dataset_to_json, report_to_json
from chabagan.adapters.attribution_json import attribution_to_json, observations_to_json, revision_to_json
from chabagan.adapters.reasoner_factory import build_reasoner
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.attribution.attribute import attribute
from chabagan.core.errors import ConfigError
from chabagan.core.model import Dataset
from chabagan.core.observe import observe
from chabagan.core.ports import Reasoning
from chabagan.settings import Settings


class ApiError(Exception):
    """A failure the caller can act on, sent in the statement's error shape (Section 12)."""

    def __init__(self, status: int, code: str, message: str, detail: str):
        self.status = status
        self.body = {"error": code, "message": message, "detail": detail}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = SqliteMetricsStore(settings.database_path)
    evidence = SqliteEvidenceStore(settings.database_path)
    reasoners: dict[AgentConfig, Reasoning] = {}
    app = FastAPI(title="CHA-BAGAN OPS AI")

    def configured_reasoner() -> Reasoning:
        """config/agent.yaml is read on every call; one reasoner is kept per distinct setting."""
        config = load_agent_config(settings.agent_config_path)
        if config not in reasoners:
            reasoners[config] = build_reasoner(config, settings)
        return reasoners[config]

    def stored_dataset(dataset_id: str) -> Dataset:
        found = store.get_dataset(dataset_id)
        if found is None:
            # An unknown identifier is reported, never swapped for a valid one.
            raise ApiError(
                404,
                "DATASET_NOT_FOUND",
                f"No dataset named '{dataset_id}' is stored.",
                "List the stored datasets with GET /api/datasets, or replay fixtures with: python -m chabagan.ingest",
            )
        return found

    @app.exception_handler(ApiError)
    async def api_error(_request, error: ApiError):
        return JSONResponse(status_code=error.status, content=error.body)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, error: RequestValidationError):
        fields = ", ".join(".".join(str(part) for part in problem["loc"]) for problem in error.errors())
        body = {
            "error": "INPUT_INVALID",
            "message": f"Invalid or missing input: {fields}.",
            "detail": "Correct the named field and retry, for example /api/observe?dataset=part1/A.",
        }
        return JSONResponse(status_code=422, content=body)

    @app.exception_handler(HTTPException)
    async def http_error(_request, error: HTTPException):
        code = "NOT_FOUND" if error.status_code == 404 else f"HTTP_{error.status_code}"
        body = {"error": code, "message": str(error.detail), "detail": "See the routes listed under /docs."}
        return JSONResponse(status_code=error.status_code, content=body)

    @app.exception_handler(ConfigError)
    async def config_error(_request, error: ConfigError):
        body = {
            "error": "CONFIG_INVALID",
            "message": str(error),
            "detail": "Fix the configuration file and retry. The stored data is untouched.",
        }
        return JSONResponse(status_code=500, content=body)

    @app.get("/api/datasets")
    def list_datasets():
        return [dataset_to_json(dataset) for dataset in store.list_datasets()]

    @app.get("/api/slo")
    def get_slo():
        return config_to_json(load_slo_config(settings.slo_config_path))

    @app.get("/api/observe")
    def observe_dataset(dataset: str):
        # The configuration is read on every call, so an edit recomputes the
        # result from the same stored requests.
        config = load_slo_config(settings.slo_config_path)
        return report_to_json(observe(stored_dataset(dataset), config, store))

    @app.get("/api/attribute")
    def attribute_dataset(dataset: str):
        """The Attribute stage: the cause of each failure, or the reason none is named."""
        config = load_slo_config(settings.slo_config_path)
        report = observe(stored_dataset(dataset), config, store)
        attribution = attribute(report, config, store, evidence, evidence, evidence, configured_reasoner())
        return attribution_to_json(attribution)

    @app.get("/api/observations")
    def list_observations(dataset: str):
        """The stored metric series, log lines and trace spans of a dataset."""
        found = stored_dataset(dataset)
        return observations_to_json(
            store.metric_series(found.id), evidence.log_lines(found.id), evidence.trace_spans(found.id)
        )

    @app.get("/api/revisions")
    def list_revisions(dataset: str):
        """The configuration history of a dataset, with author and message."""
        found = stored_dataset(dataset)
        return [revision_to_json(revision) for revision in evidence.config_revisions(found.id)]

    return app


app = create_app()
