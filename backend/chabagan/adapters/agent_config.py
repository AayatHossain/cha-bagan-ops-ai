"""Reads config/agent.yaml: which reasoner the Attribute stage uses."""
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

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
