"""Builds the incident service over a real SQLite database, with a fixed clock and the shipped roles."""
from datetime import datetime, timezone

from chabagan.adapters.roles_config import load_roles
from chabagan.adapters.safety_config import load_safety_config
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.core.attribution.rule_reasoner import RuleReasoner
from chabagan.core.incidents.service import IncidentService, Settings, Telemetry
from chabagan.settings import shipped_config

from fakes import FixedClock

WALL_START = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
SRE, PLATFORM_ENGINEER, OWNER, MANAGER, MACHINE = "sre-demo", "platform-demo", "owner-demo", "manager-demo", "auto-agent"


def incident_service(database_path, config, reasoner=None, clock=None) -> IncidentService:
    store, evidence = SqliteMetricsStore(database_path), SqliteEvidenceStore(database_path)
    roles = load_roles(shipped_config("roles.yaml"))
    safety = load_safety_config(shipped_config("safety.yaml"))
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
        ),
    )


def opened(service: IncidentService, scenario: str) -> str:
    """Replay a corrected scenario and return the id of the incident it opened."""
    (decision,) = service.replay(f"corrected/{scenario}", SRE)
    assert decision.opened
    return decision.incident_id
