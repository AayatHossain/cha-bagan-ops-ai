"""Builds the incident service over a real SQLite database, with a fixed clock and the shipped roles."""
from datetime import datetime, timezone

from chabagan.adapters.agent_config import load_agent_settings
from chabagan.adapters.roles_config import load_roles
from chabagan.adapters.safety_config import load_safety_config
from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.core.attribution.rule_reasoner import RuleReasoner
from chabagan.core.incidents.cause_review import CauseReview
from chabagan.core.incidents.service import IncidentService, Settings, Telemetry
from chabagan.core.remediation.service import RemediationService
from chabagan.settings import shipped_config

from fakes import FixedClock

WALL_START = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
SRE, PLATFORM_ENGINEER, OWNER, MANAGER, MACHINE = "sre-demo", "platform-demo", "owner-demo", "manager-demo", "auto-agent"


def incident_service(database_path, config, reasoner=None, clock=None, kill_switch=None) -> IncidentService:
    store, evidence = SqliteMetricsStore(database_path), SqliteEvidenceStore(database_path)
    roles = load_roles(shipped_config("roles.yaml"))
    safety = load_safety_config(shipped_config("safety.yaml"))
    agent = load_agent_settings(shipped_config("agent.yaml"))
    return IncidentService(
        telemetry=Telemetry(metrics=store, logs=evidence, traces=evidence, changes=evidence),
        audit=SqliteAuditStore(database_path),
        clock=clock or FixedClock(WALL_START),
        listeners=[SqliteNotifier(database_path)],
        settings=Settings(
            slo=lambda: config,
            roles=lambda: roles,
            reasoning=lambda: reasoner or RuleReasoner(),
            safety=lambda: safety,
            agent=lambda: agent,
            kill_switch=kill_switch or (lambda: False),
        ),
    )


def opened(service: IncidentService, scenario: str) -> str:
    """Replay a corrected scenario and return the id of the incident it opened."""
    (decision,) = service.replay(f"corrected/{scenario}", SRE)
    assert decision.opened
    return decision.incident_id


def remediation_service(incidents: IncidentService, database_path) -> RemediationService:
    """Steps 12 and 13 over the same database: the simulated cluster and the outbox in SQLite."""
    cluster = SimulatedCluster(database_path)
    return RemediationService(incidents, cluster=cluster, aftermath=cluster, outbox=SqliteAuditStore(database_path))


def confirm_cause(service: IncidentService, incident_id: str, actor: str = SRE) -> None:
    """The operator confirms the platform's proposed cause, as on the page."""
    cause = service.incident(incident_id).cause
    field = cause["fields"][0]
    service.review_cause(
        incident_id,
        CauseReview(
            actor=actor, object_kind=cause["object_kind"], object_name=cause["object_name"], field=field["field"],
            previous_value=field["previous_value"], current_value=field["current_value"], change_event=cause["change_event"],
        ),
    )


def planned(service: IncidentService, scenario: str):
    """Replay, confirm the cause and plan the fix. Returns the incident with its plan."""
    incident_id = opened(service, scenario)
    confirm_cause(service, incident_id)
    return service.propose_plan(incident_id, SRE)


def plan_action(incident, step: str) -> dict:
    return next(action for action in incident.plan["actions"] if action["step"] == step)
