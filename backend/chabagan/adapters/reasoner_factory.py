"""Builds the reasoner that config/agent.yaml asks for."""
from chabagan.adapters.agent_config import FAULT, LLM, AgentConfig
from chabagan.adapters.fault_reasoner import FaultReasoner
from chabagan.adapters.openai_reasoner import OpenAiReasoner
from chabagan.adapters.reasoning_cache import SqliteReasoningCache
from chabagan.core.attribution.rule_reasoner import RuleReasoner
from chabagan.core.ports import Reasoning
from chabagan.settings import Settings


def build_reasoner(config: AgentConfig, settings: Settings) -> Reasoning:
    if config.adapter == LLM:
        return OpenAiReasoner(config.llm, settings.llm_api_key, SqliteReasoningCache(settings.database_path))
    if config.adapter == FAULT:
        return FaultReasoner(settings.fixtures_dir / "agentic" / "llm-faults.json")
    return RuleReasoner()
