"""The composition root: builds the core services with their adapters plugged in.

The API and the separate worker process both start from here, so they always
run the same platform on the same database.
"""
from dataclasses import dataclass
from typing import Callable

from chabagan.adapters.agent_config import AgentConfig, load_agent_config
from chabagan.adapters.reasoner_factory import build_reasoner
from chabagan.adapters.roles_config import load_roles
from chabagan.adapters.safety_config import load_safety_config
from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.adapters.system_clock import SystemClock
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.incidents.service import IncidentService, Telemetry
from chabagan.core.incidents.service import Settings as CommandSettings
from chabagan.core.ports import Reasoning
from chabagan.core.remediation.service import RemediationService
from chabagan.settings import Settings, shipped_config


@dataclass(frozen=True)
class Platform:
    store: SqliteMetricsStore
    evidence: SqliteEvidenceStore
    audit: SqliteAuditStore
    notifier: SqliteNotifier
    cluster: SimulatedCluster
    incidents: IncidentService
    remediation: RemediationService
    reasoner: Callable[[], Reasoning]


def build_platform(settings: Settings) -> Platform:
    store = SqliteMetricsStore(settings.database_path)
    evidence = SqliteEvidenceStore(settings.database_path)
    audit = SqliteAuditStore(settings.database_path)
    notifier = SqliteNotifier(settings.database_path)
    cluster = SimulatedCluster(settings.database_path)
    reasoners: dict[AgentConfig, Reasoning] = {}

    def configured_reasoner() -> Reasoning:
        """config/agent.yaml is read on every call; one reasoner is kept per distinct setting."""
        config = load_agent_config(settings.agent_config_path)
        if config not in reasoners:
            reasoners[config] = build_reasoner(config, settings)
        return reasoners[config]

    incidents = IncidentService(
        telemetry=Telemetry(metrics=store, logs=evidence, traces=evidence, changes=evidence),
        audit=audit,
        clock=SystemClock(),
        listeners=[notifier],
        settings=CommandSettings(
            slo=lambda: load_slo_config(settings.slo_config_path),
            roles=lambda: load_roles(settings.roles_config_path or shipped_config("roles.yaml")),
            reasoning=configured_reasoner,
            safety=lambda: load_safety_config(settings.safety_config_path or shipped_config("safety.yaml")),
        ),
    )
    remediation = RemediationService(incidents, cluster=cluster, aftermath=cluster, outbox=audit)
    return Platform(store, evidence, audit, notifier, cluster, incidents, remediation, configured_reasoner)
