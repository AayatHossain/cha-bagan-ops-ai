"""HTTP API. Turns web requests into calls on the domain core.

Run it with:  uvicorn chabagan.adapters.api:app --port 8000
"""
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException

from chabagan.adapters.api_json import (
    config_to_json,
    counter_analysis_to_json,
    counter_report_to_json,
    dataset_to_json,
    report_to_json,
)
from chabagan.adapters.attribution_json import (
    attribution_to_json,
    change_to_json,
    counter_to_json,
    observations_to_json,
    revision_to_json,
)
from chabagan.adapters.incident_json import (
    decision_to_json,
    event_to_json,
    incident_summary_to_json,
    incident_to_json,
    roles_to_json,
)
from chabagan.adapters.api_custom import create_custom_router
from chabagan.adapters.api_git import create_git_router
from chabagan.adapters.api_health import create_health_router
from chabagan.adapters.api_learning import learning_router
from chabagan.adapters.api_platform import platform_router
from chabagan.adapters.api_telemetry import telemetry_router, with_links
from chabagan.adapters.self_instrument import instrument
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.attribution.attribute import attribute
from chabagan.core.attribution.rule_reasoner import RuleReasoner
from chabagan.core.learning.answers import counter_answers, first_answer, request_row_answers
from chabagan.core.learning.calibration import load_expectations
from chabagan.core.counter_slo.export import openslo, prometheus_rules
from chabagan.core.counter_slo.observe import observe_counters
from chabagan.core.errors import ConfigError
from chabagan.core.incidents import errors as refusals
from chabagan.core.incidents.cause_review import ATTRIBUTE, DECLINE, CauseReview
from chabagan.core.model import Dataset
from chabagan.core.observe import observe
from chabagan.core.planning.ladder import LADDER
from chabagan.core.remediation.service import ActionRequest
from chabagan.settings import PROJECT_ROOT, Settings
from chabagan.wiring import build_platform
from chabagan.worker import start_in_background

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
    (refusals.ApprovalRequired, 409, "APPROVAL_REQUIRED"),
    (refusals.RecentHumanChange, 409, "RECENT_HUMAN_CHANGE"),
    (refusals.VerificationRequired, 409, "VERIFICATION_REQUIRED"),
    (refusals.AutonomyTooLow, 409, "AUTONOMY_TOO_LOW"),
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


class ActionBody(BaseModel):
    """POST /incidents/{id}/actions, as in the Section 12 worked request."""

    actor: str
    plan_id: str
    action_id: str
    idempotency_key: str
    action: str | None = None
    target: str | None = None


class AgentStartBody(BaseModel):
    actor: str
    policy: str | None = None  # rules, llm or fault; the configured one when left out


class KillSwitchBody(BaseModel):
    actor: str
    on: bool
    reason: str | None = None


class AutonomyBody(BaseModel):
    actor: str
    step: str
    level: str
    reason: str | None = None


class PlanEditBody(BaseModel):
    actor: str
    action_id: str
    changes: dict[str, str]  # field -> the value the action should set instead
    reason: str | None = None


class ApiError(Exception):
    """A failure the caller can act on, sent in the statement's error shape (Section 12)."""

    def __init__(self, status: int, code: str, message: str, detail: str):
        self.status = status
        self.body = {"error": code, "message": message, "detail": detail}


def _learning_routes(settings: Settings, platform):
    """Learn (R14). Calibration uses the rules reasoner, so measuring accuracy never makes a paid model call."""
    request_rows = request_row_answers(platform.store, platform.evidence, platform.evidence, platform.evidence,
                                       load_slo_config(settings.slo_config_path), RuleReasoner())
    expectations_file = PROJECT_ROOT / "backend" / "tests" / "acceptance" / "calibration.json"
    return learning_router(
        platform.incidents,
        first_answer(counter_answers(platform.incidents), request_rows),
        lambda: load_expectations(json.loads(expectations_file.read_text(encoding="utf-8"))),
        lambda: load_slo_config(settings.slo_config_path).display_utc_offset,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    platform = build_platform(settings)
    store, evidence, notifier = platform.store, platform.evidence, platform.notifier
    incidents, remediation = platform.incidents, platform.remediation
    configured_reasoner = platform.reasoner

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop = start_in_background(platform) if settings.inline_worker else None
        yield
        if stop is not None:
            stop.set()

    app = FastAPI(title="CHA-BAGAN OPS AI", lifespan=lifespan)
    instrumented = instrument(platform, app, settings)  # R13: the platform's own traces, metrics (GET /metrics) and logs
    app.include_router(platform_router(platform, instrumented))
    app.include_router(_learning_routes(settings, platform))
    signals = incidents.telemetry  # the ports every stage reads: stored fixtures, or the live backends (config/telemetry.yaml)
    app.include_router(telemetry_router(platform.live, signals, lambda dataset_id: stored_dataset(dataset_id)))
    app.include_router(create_custom_router(store, evidence))  # a problem typed into a form, stored as a new dataset
    app.include_router(create_git_router(store, evidence, incidents.settings.roles, incidents.settings.safety,
                                         settings.database_path.parent / "git", settings.database_path))

    def roles():
        return incidents.settings.roles()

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

    @app.get("/api/counter-slo")
    def counter_slo(dataset: str):
        """Part II: every counter SLO judged minute by minute over the dataset's 72 hours, with each alert's timeline."""
        report = observe_counters(stored_dataset(dataset), load_slo_config(settings.slo_config_path), signals.metrics)
        if report is None:
            raise ApiError(404, "NO_COUNTERS", f"{dataset} holds no counters, or no counter SLO is configured.",
                           "Counter SLOs are set under counter_slos in config/slo.yaml; Part II datasets hold the counters.")
        return counter_report_to_json(report)

    @app.get("/api/counter-attribution")
    def counter_attribution(dataset: str):
        """Part II: the cause searched across four change sources and ranked by mechanism (R10). Reads only."""
        stored_dataset(dataset)
        analysis = incidents.counter_analysis_for(dataset)
        if analysis is None:
            raise ApiError(404, "NO_COUNTERS", f"{dataset} has request rows: use /api/attribute.", "Part II datasets hold counters only.")
        return with_links(counter_analysis_to_json(analysis), platform.live, dataset)

    @app.get("/api/slo/export")
    def export_slo(format: str = "openslo"):
        """The counter SLOs as OpenSLO documents or as Prometheus alerting rules."""
        config = load_slo_config(settings.slo_config_path)
        if config.counter_slos is None:
            raise ApiError(404, "NO_COUNTER_SLOS", "No counter SLO is configured.", "Add counter_slos to config/slo.yaml.")
        if format not in ("openslo", "prometheus"):
            raise ApiError(422, "INPUT_INVALID", "format must be openslo or prometheus.", "Use ?format=openslo or ?format=prometheus.")
        text = openslo(config.counter_slos) if format == "openslo" else prometheus_rules(config.counter_slos, config.burn_rate_ladder)
        return PlainTextResponse(text, media_type="application/yaml")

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
        return {
            **observations_to_json(store.metric_series(found.id), signals.logs.log_lines(found.id), signals.traces.trace_spans(found.id)),
            "counters": [counter_to_json(series) for series in signals.metrics.counter_series(found.id)],
            "context": store.dataset_context(found.id),
        }

    @app.get("/api/changes")
    def list_changes(dataset: str):
        """Every change from the four sources (git, gitops, the Kubernetes audit log, feature flags), oldest first."""
        found = stored_dataset(dataset)
        return [change_to_json(change) for change in evidence.change_records(found.id)]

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
        return incident_view(incidents.incident(incident_id))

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

    @app.post("/api/incidents/{incident_id}/actions")
    def run_action(incident_id: str, body: ActionBody):
        """Queue an allowed or approved action. The same idempotency key again applies nothing and returns the first outcome."""
        answer = remediation.request_action(incident_id, ActionRequest(**body.model_dump()))
        return {
            "idempotency_key": answer.idempotency_key,
            "replayed": answer.replayed,
            "outcome": answer.outcome,
            "incident": incident_to_json(answer.incident),
        }

    @app.post("/api/incidents/{incident_id}/verification")
    def verify(incident_id: str, body: ActorRequest):
        """Measure the window after the action again; record the recovery, or send the incident back to planning."""
        return incident_to_json(remediation.verify(incident_id, body.actor))

    @app.post("/api/incidents/{incident_id}/two-part-check")
    def two_part_check(incident_id: str, body: ActorRequest):
        """R12: record whether the cause is removed and whether the symptom resolved, as two separate facts."""
        return incident_to_json(incidents.check_cause_and_symptom(incident_id, body.actor))

    @app.post("/api/incidents/{incident_id}/closure")
    def close(incident_id: str, body: ActorRequest):
        """A person closes the incident, only after a recorded recovery. A refused closure is recorded."""
        return incident_to_json(remediation.close(incident_id, body.actor, body.reason))

    @app.post("/api/incidents/{incident_id}/reopen")
    def reopen(incident_id: str, body: ActorRequest):
        return incident_to_json(remediation.reopen(incident_id, body.actor, body.reason))

    def incident_view(incident) -> dict:
        """The incident with the autonomy level of every ladder step and the kill switch, as the page needs them."""
        return {
            **incident_to_json(incident),
            "autonomy": {step: incidents.autonomy_level(incident, step) for step, _title in LADDER},
            "kill_switch": platform.agent_store.kill_switch(),
        }

    @app.post("/api/incidents/{incident_id}/agent")
    def start_agent(incident_id: str, body: AgentStartBody):
        """Start a bounded agent run. The worker runs it step by step; a person can take it over at any step."""
        return platform.agent.start(incident_id, body.actor, body.policy).record()

    @app.get("/api/incidents/{incident_id}/agent")
    def agent_runs(incident_id: str):
        """Every agent run on the incident, with its full trajectory, to replay step by step."""
        incidents.incident(incident_id)
        return {
            "runs": [
                {**run.record(), "steps": [step.record() for step in platform.agent_store.steps(run.id)]}
                for run in platform.agent_store.runs(incident_id)
            ]
        }

    @app.post("/api/agent/runs/{run_id}/takeover")
    def take_over(run_id: str, body: ActorRequest):
        return platform.agent.take_over(run_id, body.actor, body.reason).record()

    @app.get("/api/agent/kill-switch")
    def kill_switch():
        return platform.agent_store.kill_switch()

    @app.post("/api/agent/kill-switch")
    def set_kill_switch(body: KillSwitchBody):
        """On: every incident drops to L0 and running agents stop before their next step."""
        return platform.agent.set_kill_switch(body.actor, body.on, body.reason)

    @app.post("/api/incidents/{incident_id}/autonomy")
    def set_autonomy(incident_id: str, body: AutonomyBody):
        return incident_view(incidents.set_autonomy(incident_id, body.actor, body.step, body.level, body.reason))

    @app.post("/api/incidents/{incident_id}/plans/{plan_id}/edit")
    def edit_plan(incident_id: str, plan_id: str, body: PlanEditBody):
        """A person changes an action's values; the edit is kept as a correction and checked by the gate again."""
        return incident_view(incidents.edit_plan(incident_id, body.actor, plan_id, body.action_id, body.changes, body.reason))

    # Liveness (/api/health) and readiness (/api/ready) for the load balancer (R17).
    app.include_router(create_health_router(platform, settings))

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

