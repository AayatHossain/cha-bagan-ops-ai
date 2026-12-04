"""Autonomy levels (statement R15): how far the platform may act on its own, per action.

    L0 observe · L1 suggest (a person confirms each proposal) · L2 act after a person approves the exact action
    · L3 act within the guardrails (idempotent, reversible, allowed by the safety gate)

A level comes from config/agent.yaml, then from a person's change on the incident. The kill switch drops every
incident to L0. Nothing the model says can raise a level: only these two sources are read.
"""
from chabagan.core.agent.settings import LEVELS, AgentSettings

L0, L1, L2, L3 = LEVELS


def level_for(step: str, settings: AgentSettings, overrides: dict[str, str], kill_switch: bool) -> str:
    if kill_switch or settings.kill_switch:
        return L0
    return overrides.get(step) or settings.per_action.get(step) or settings.default_level


def at_least(level: str, wanted: str) -> bool:
    return LEVELS.index(level) >= LEVELS.index(wanted)
