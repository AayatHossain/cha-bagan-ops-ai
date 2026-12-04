"""HTTP API. Turns web requests into calls on the domain core.

Run it with:  uvicorn chabagan.adapters.api:app --port 8000
"""
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from chabagan.adapters.agent_config import AgentConfig, load_agent_config
from chabagan.adapters.api_json import config_to_json, dataset_to_json, report_to_json
from chabagan.adapters.attribution_json import attribution_to_json, observations_to_json, revision_to_json
from chabagan.adapters.incident_json import (
    decision_to_json,
    event_to_json,
    incident_summary_to_json,
    incident_to_json,
    roles_to_json,
)
from chabagan.adapters.reasoner_factory import build_reasoner
from chabagan.adapters.roles_config import load_roles
from chabagan.adapters.safety_config import load_safety_config
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.system_clock import SystemClock
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.attribution.attribute import attribute
from chabagan.core.errors import ConfigError
from chabagan.core.incidents import errors as refusals
from chabagan.core.incidents.cause_review import ATTRIBUTE, DECLINE, CauseReview
from chabagan.core.incidents.service import IncidentService
from chabagan.core.incidents.service import Settings as CommandSettings
from chabagan.core.incidents.service import Telemetry
from chabagan.core.model import Dataset
from chabagan.core.observe import observe
from chabagan.core.ports import Reasoning
from chabagan.settings import Settings, shipped_config

# How each kind of refusal is answered (statement Section 12). The three 409s differ by code.
REFUSAL_ANSWERS = [
    (refusals.InvalidInput, 422, "INPUT_INVALID"),
    (refusals.NotFound, 404, "NOT_FOUND"),
    (refusals.NotPermitted, 403, "NOT_PERMITTED"),
    (refusals.ConcurrentChange, 409, "CONCURRENT_CHANGE"),
    (refusals.TransitionNotAllowed, 409, "WRONG_STATUS"),
    (refusals.CauseNotConfirmed, 409, "CAUSE_NOT_CONFIRMED"),
    (refusals.ActionNotPending, 409, "ACTION_NOT_PENDING"),
    (refusals.RefusedByGuard, 409, "REFUSED_BY_GUARD"),
]


class ReplayRequest(BaseModel):
    dataset: str
    actor: str


class AttributionRequest(BaseModel):
    """The operator's answer to a cause. The Section 12 worked body is accepted as is (decision defaults to attribute)."""

    actor: str
    decision: str = ATTRIBUTE
    object_kind: str | None = None
    object_name: str | None = None
    field: str | None = None
    previous_value: str | int | float | None = None
    current_value: str | int | float | None = None
    change_event: str | None = None
    ruled_out: list[str] = []
    evidence: list[str] = []
    reason: str | None = None

    def to_review(self) -> CauseReview:
        values = self.model_dump()
        for name in ("previous_value", "current_value"):
            values[name] = None if values[name] is None else str(values[name])
        values["ruled_out"] = tuple(self.ruled_out)
        values["evidence"] = tuple(self.evidence)
        return CauseReview(**values)


class IncidentChange(BaseModel):
    """PATCH /incidents/{id}: change the severity with a reason, or move the incident back to review."""

    actor: str
    severity: str | None = None
    status: str | None = None
    reason: str | None = None


class ActorRequest(BaseModel):
    actor: str
    reason: str | None = None


class ApprovalRequest(BaseModel):
    """Approve or reject one held action, or escalate the incident."""

    actor: str
    decision: str
    action_id: str | None = None
    reason: str | None = None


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
    notifier = SqliteNotifier(settings.database_path)
    app = FastAPI(title="CHA-BAGAN OPS AI")

    def configured_reasoner() -> Reasoning:
        """config/agent.yaml is read on every call; one reasoner is kept per distinct setting."""
        config = load_agent_config(settings.agent_config_path)
        if config not in reasoners:
            reasoners[config] = build_reasoner(config, settings)
        return reasoners[config]

    def roles():
        return load_roles(settings.roles_config_path or shipped_config("roles.yaml"))

    incidents = IncidentService(
        telemetry=Telemetry(metrics=store, logs=evidence, traces=evidence, changes=evidence),
        audit=SqliteAuditStore(settings.database_path),
        clock=SystemClock(),
        listeners=[notifier],
        settings=CommandSettings(
            slo=lambda: load_slo_config(settings.slo_config_path),
            roles=roles,
            reasoning=configured_reasoner,
            safety=lambda: load_safety_config(settings.safety_config_path or shipped_config("safety.yaml")),
        ),
    )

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

    @app.exception_handler(refusals.CommandRefused)
    async def command_refused(_request, refusal: refusals.CommandRefused):
        status, code = next((status, code) for kind, status, code in REFUSAL_ANSWERS if isinstance(refusal, kind))
        return JSONResponse(status_code=status, content={"error": code, "message": refusal.message, "detail": refusal.detail})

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

    @app.get("/api/services")
    def list_services(dataset: str):
        """The service directory: owning team and whether the service is on the edge request path."""
        found = stored_dataset(dataset)
        return [
            {"id": entry.id, "owner": entry.owner, "edge_path": entry.edge_path}
            for entry in store.service_directory(found.id)
        ]

    @app.get("/api/accounts")
    def list_accounts():
        """The demo accounts the role switcher offers, and what each role may do."""
        return roles_to_json(roles())

    @app.post("/api/replays")
    def replay(body: ReplayRequest):
        """Replay a stored dataset: the platform decides by itself whether it holds an incident."""
        return [decision_to_json(decision) for decision in incidents.replay(body.dataset, body.actor)]

    @app.get("/api/incidents")
    def list_incidents(severity: str | None = None, status: str | None = None, service: str | None = None):
        found = incidents.incidents(severity=severity, status=status, service=service)
        return [incident_summary_to_json(incident) for incident in sorted(found, key=lambda item: item.id, reverse=True)]

    @app.get("/api/incidents/{incident_id}")
    def get_incident(incident_id: str):
        return incident_to_json(incidents.incident(incident_id))

    @app.post("/api/incidents/{incident_id}/attribution")
    def review_cause(incident_id: str, body: AttributionRequest):
        """Confirm or correct the cause, decline it and ask for review, or ask the platform to try again."""
        return incident_to_json(incidents.review_cause(incident_id, body.to_review()))

    @app.patch("/api/incidents/{incident_id}")
    def change_incident(incident_id: str, body: IncidentChange):
        if body.status is not None:
            if body.status != "NEEDS_REVIEW":
                raise refusals.InvalidInput("status can only be set to NEEDS_REVIEW here.", "Other moves follow the incident's own commands.")
            review = CauseReview(actor=body.actor, decision=DECLINE, reason=body.reason)
            return incident_to_json(incidents.review_cause(incident_id, review))
        return incident_to_json(incidents.change_severity(incident_id, body.actor, body.severity, body.reason))

    @app.post("/api/incidents/{incident_id}/plans")
    def propose_plan(incident_id: str, body: ActorRequest):
        """A fix plan from the recovery ladder, with every guard's answer per action."""
        return incident_to_json(incidents.propose_plan(incident_id, body.actor))

    @app.post("/api/incidents/{incident_id}/approvals")
    def decide_action(incident_id: str, body: ApprovalRequest):
        return incident_to_json(incidents.decide_action(incident_id, body.actor, body.decision, body.action_id, body.reason))

    @app.post("/api/incidents/{incident_id}/resume")
    def resume(incident_id: str, body: ActorRequest):
        """A human takes ownership of an escalated incident."""
        return incident_to_json(incidents.resume(incident_id, body.actor, body.reason))

    @app.get("/api/history/{entity_id}")
    def get_history(entity_id: str):
        """The decision history of an incident, a plan or an action."""
        return [event_to_json(event) for event in incidents.history(entity_id)]

    @app.get("/api/notifications")
    def list_notifications():
        """Pages, tickets, approval requests and escalations, newest first."""
        return notifier.list()

    return app


app = create_app()
