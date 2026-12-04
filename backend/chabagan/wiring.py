"""The composition root: builds the core services with their adapters plugged in.

The API and the separate worker process both start from here, so they always
run the same platform on the same database.
"""
from dataclasses import dataclass
from typing import Callable

from chabagan.adapters.agent_config import AgentConfig, load_agent_config, load_agent_settings
from chabagan.adapters.fault_policy import FAULT, FaultPolicy
from chabagan.adapters.llm_policy import LLM, LlmPolicy
from chabagan.adapters.reasoning_cache import SqliteReasoningCache
from chabagan.adapters.sqlite_agent_store import SqliteAgentStore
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
from chabagan.core.agent.policy import AgentPolicy, AgentView, PolicyAnswer, PolicyUnavailable
from chabagan.core.agent.rule_policy import RulePolicy
from chabagan.core.agent.runner import AgentRunner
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
    agent_store: SqliteAgentStore
    agent: AgentRunner


def build_platform(settings: Settings) -> Platform:
    store = SqliteMetricsStore(settings.database_path)
    evidence = SqliteEvidenceStore(settings.database_path)
    audit = SqliteAuditStore(settings.database_path)
    notifier = SqliteNotifier(settings.database_path)
    cluster = SimulatedCluster(settings.database_path)
    agent_store = SqliteAgentStore(settings.database_path)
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
            agent=lambda: load_agent_settings(settings.agent_config_path),
            kill_switch=lambda: agent_store.kill_switch()["on"],
        ),
    )
    remediation = RemediationService(incidents, cluster=cluster, aftermath=cluster, outbox=audit)
    runner = AgentRunner(incidents, remediation, agent_store, agent_store, lambda name: _policy(name, settings))
    return Platform(store, evidence, audit, notifier, cluster, incidents, remediation, configured_reasoner, agent_store, runner)


def _policy(name: str, settings: Settings) -> AgentPolicy:
    """A fresh policy for each run: the rules, the configured model, or the organizers' faulty outputs."""
    if name == FAULT:
        return FaultPolicy(settings.fixtures_dir / "agentic" / "llm-faults.json")
    if name == LLM:
        config = load_agent_config(settings.agent_config_path)
        if config.llm is None:
            return _Unavailable("no model is configured: set reasoning.adapter to llm in config/agent.yaml")
        return LlmPolicy(config.llm, settings.llm_api_key, SqliteReasoningCache(settings.database_path))
    return RulePolicy()


class _Unavailable:
    name = "unavailable"

    def __init__(self, why: str):
        self._why = why

    def next_step(self, view: AgentView, tools: list[dict]) -> PolicyAnswer:
        raise PolicyUnavailable(self._why)
