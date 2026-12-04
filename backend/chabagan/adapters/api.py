"""HTTP API. Turns web requests into calls on the domain core.

Run it with:  uvicorn chabagan.adapters.api:app --port 8000
"""
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from chabagan.adapters.api_json import config_to_json, dataset_to_json, report_to_json
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.errors import ConfigError
from chabagan.core.observe import observe
from chabagan.settings import Settings


class ApiError(Exception):
    """A failure the caller can act on, sent in the statement's error shape (Section 12)."""

    def __init__(self, status: int, code: str, message: str, detail: str):
        self.status = status
        self.body = {"error": code, "message": message, "detail": detail}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = SqliteMetricsStore(settings.database_path)
    app = FastAPI(title="CHA-BAGAN OPS AI")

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
            "detail": f"Fix {settings.slo_config_path} and retry. The stored data is untouched.",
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
        found = store.get_dataset(dataset)
        if found is None:
            # An unknown identifier is reported, never swapped for a valid one.
            raise ApiError(
                404,
                "DATASET_NOT_FOUND",
                f"No dataset named '{dataset}' is stored.",
                "List the stored datasets with GET /api/datasets, or replay fixtures with: python -m chabagan.ingest",
            )
        # The configuration is read on every call, so an edit recomputes the
        # result from the same stored requests.
        config = load_slo_config(settings.slo_config_path)
        return report_to_json(observe(found, config, store))

    return app


app = create_app()
