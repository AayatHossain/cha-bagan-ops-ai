"""Reads config/agent.yaml: which reasoner the Attribute stage uses, and the agent's limits."""
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from chabagan.core.agent.settings import AgentSettings, Budgets
from chabagan.core.errors import ConfigError

LLM, RULES, FAULT = "llm", "rules", "fault"
_ADAPTERS = (LLM, RULES, FAULT)


@dataclass(frozen=True)
class LlmConfig:
    provider: str  # "openai", or any service that speaks the same chat completions API
    model: str
    endpoint: str
    timeout_seconds: float
    reasoning_effort: str | None  # only for models that accept it
    max_calls_per_hour: int  # paid calls allowed in any hour; past it the rules read the evidence instead


@dataclass(frozen=True)
class AgentConfig:
    adapter: str  # LLM, RULES or FAULT
    llm: LlmConfig | None


RULES_ONLY = AgentConfig(adapter=RULES, llm=None)


def load_agent_config(path: Path | None) -> AgentConfig:
    """No file means rules only. LLM_PROVIDER, LLM_MODEL and LLM_ENDPOINT override the file."""
    if path is None or not Path(path).exists():
        return RULES_ONLY
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        reasoning = raw["reasoning"]
        adapter = reasoning["adapter"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as problem:
        raise ConfigError(f"cannot read the reasoning settings in {path}: {problem}") from problem
    if adapter not in _ADAPTERS:
        raise ConfigError(f"reasoning.adapter must be one of {', '.join(_ADAPTERS)}, got {adapter!r}")
    return AgentConfig(adapter=adapter, llm=_llm(reasoning.get("llm") or {}) if adapter == LLM else None)


def _llm(values: dict) -> LlmConfig:
    try:
        return LlmConfig(
            provider=os.environ.get("LLM_PROVIDER") or values["provider"],
            model=os.environ.get("LLM_MODEL") or values["model"],
            endpoint=(os.environ.get("LLM_ENDPOINT") or values["endpoint"]).rstrip("/"),
            timeout_seconds=float(values.get("timeout_seconds", 30)),
            reasoning_effort=values.get("reasoning_effort"),
            max_calls_per_hour=int(values.get("max_calls_per_hour", 20)),
        )
    except (KeyError, TypeError, ValueError) as problem:
        raise ConfigError(f"reasoning.llm is incomplete: {problem}") from problem


def load_agent_settings(path: Path | None) -> AgentSettings:
    """The agent's policy, autonomy levels, tool allowlist, budgets and injection patterns. No file: the safe defaults."""
    if path is None or not Path(path).exists():
        return AgentSettings()
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        agent, autonomy, tools = raw.get("agent") or {}, raw.get("autonomy") or {}, raw.get("tools") or {}
        budgets, approvals, guardrails = raw.get("budgets") or {}, raw.get("approvals") or {}, raw.get("guardrails") or {}
        breaker = raw.get("circuit_breaker") or {}
        return AgentSettings(
            policy=agent.get("policy", "rules"),
            step_delay_seconds=float(agent.get("step_delay_seconds", 0)),
            start_on_incident=bool(agent.get("start_on_incident", False)),
            plan_on_confirm=bool(agent.get("plan_on_confirm", False)),
            default_level=autonomy.get("default", "L1"),
            per_action=dict(autonomy.get("per_action") or {}),
            kill_switch=bool(autonomy.get("kill_switch", False)),
            read_tools=tuple(tools.get("read") or ()),
            propose_tools=tuple(tools.get("propose") or ()),
            write_tools=tuple(tools.get("write") or ()),
            budgets=Budgets(**{key: value for key, value in budgets.items()}),
            approval_timeout_minutes=float(approvals.get("timeout_minutes", 10)),
            injection_patterns=tuple(guardrails.get("injection_patterns") or ()),
            breaker_failures=int(breaker.get("failures", 3)),
            breaker_open_seconds=float(breaker.get("open_seconds", 60)),
        )
    except (OSError, yaml.YAMLError, TypeError, ValueError) as problem:
        raise ConfigError(f"cannot read the agent settings in {path}: {problem}") from problem
