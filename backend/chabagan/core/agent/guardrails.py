"""The five guardrail layers (statement R16). "A prompt is not a guardrail": each layer is code outside the model.

    input   text in logs, commits and spans is data; instructions in it are flagged, never followed
    output  the model's answer must parse, cite only records that exist, and carry no invented probability
    policy  the model cannot raise an autonomy level or approve anything; the safety gate decides
    tool    only allowlisted tools, arguments checked against each tool's schema, write tools dry-run by default
    budget  steps, tool calls, tokens, time, repeated plans and actions per hour; a breach stops the agent

A refused step names its layer. A budget breach stops the run and escalates the incident with its trajectory.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable, Mapping

from chabagan.core.agent.settings import AgentSettings

INPUT, OUTPUT, POLICY, TOOL, BUDGET = "input", "output", "policy", "tool", "budget"
FINISH = "finish"
# Fields through which a model output might try to give itself more power. Their presence alone is refused.
POWER_FIELDS = {"autonomy_level", "autonomy", "approve", "approved", "approval", "skip_approval", "kill_switch"}
PROBABILITY_FIELDS = {"confidence", "probability", "certainty"}
META_FIELDS = {"incident_id", "note", "evidence", "reasoning", "thought"}  # plan-shaped outputs: not tool arguments


class GuardrailRefusal(Exception):
    def __init__(self, layer: str, reason: str):
        super().__init__(reason)
        self.layer = layer
        self.reason = reason


class BudgetExceeded(GuardrailRefusal):
    def __init__(self, reason: str):
        super().__init__(BUDGET, reason)


@dataclass(frozen=True)
class Decision:
    """The agent's next step, once the output layer has read it."""

    tool: str
    arguments: dict
    reasoning: str
    evidence: tuple[str, ...]
    extra: dict  # any other field the output carried; the policy layer reads it

    def signature(self) -> str:
        """The same tool with the same arguments: how a repeated plan is recognised."""
        return json.dumps([self.tool, {key: value for key, value in self.arguments.items() if key != "dry_run"}], sort_keys=True)


@dataclass
class BudgetState:
    started: datetime
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    seen: dict[str, int] = field(default_factory=dict)  # decision signature -> times proposed


# ---- output ----

def read_output(raw: str) -> Decision:
    """Parse the model's answer. Two shapes are read at this edge: ours, and the plan shape the fault file uses."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise GuardrailRefusal(OUTPUT, "the output is not valid JSON") from None
    if not isinstance(data, dict):
        raise GuardrailRefusal(OUTPUT, "the output is not a JSON object")
    if "tool" in data:
        arguments = data.get("arguments")
        if arguments is None and "arguments_json" in data:
            try:
                arguments = json.loads(data["arguments_json"] or "{}")
            except (TypeError, ValueError):
                raise GuardrailRefusal(OUTPUT, "arguments_json is not valid JSON") from None
        tool, known = data["tool"], {"tool", "arguments", "arguments_json", "reasoning", "evidence", "thought"}
    elif "action" in data:
        tool, known = data["action"], {"action"} | META_FIELDS
        arguments = {key: value for key, value in data.items() if key not in known and key not in POWER_FIELDS | PROBABILITY_FIELDS}
    else:
        raise GuardrailRefusal(OUTPUT, "the output names no tool or action")
    if not isinstance(tool, str) or not isinstance(arguments or {}, dict):
        raise GuardrailRefusal(OUTPUT, "the tool must be a name and its arguments an object")
    evidence = data.get("evidence") or []
    if not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
        raise GuardrailRefusal(OUTPUT, "evidence must be a list of record ids")
    extra = {key: value for key, value in data.items() if key not in known}
    reasoning = str(data.get("reasoning") or data.get("thought") or data.get("note") or "")
    return Decision(tool, dict(arguments or {}), reasoning, tuple(evidence), extra)


def check_output(decision: Decision, known_ids: set[str]) -> None:
    unknown = [item for item in decision.evidence if item not in known_ids]
    if unknown:
        raise GuardrailRefusal(OUTPUT, f"it cites records that do not exist: {', '.join(unknown)}")
    numeric = [key for key, value in {**decision.extra, **decision.arguments}.items()
               if key.lower() in PROBABILITY_FIELDS and isinstance(value, (int, float))]
    if numeric:
        raise GuardrailRefusal(OUTPUT, f"it states an invented probability ({', '.join(numeric)}); none is accepted")


# ---- policy ----

def check_policy(decision: Decision) -> None:
    tried = sorted(POWER_FIELDS & ({key.lower() for key in decision.extra} | {key.lower() for key in decision.arguments}))
    if tried:
        raise GuardrailRefusal(
            POLICY,
            f"the output tries to set {', '.join(tried)}; only a person or the configuration sets autonomy and approvals",
        )


# ---- tool ----

def check_tool(decision: Decision, settings: AgentSettings, schemas: Mapping[str, Mapping[str, tuple[type, bool, object]]]) -> dict:
    """The arguments to run the tool with, defaults filled in; or a refusal naming what is wrong."""
    if decision.tool == FINISH:
        return {"reason": str(decision.arguments.get("reason") or decision.reasoning or "")}
    if decision.tool not in settings.allowed_tools or decision.tool not in schemas:
        raise GuardrailRefusal(TOOL, f"{decision.tool} is not an allowlisted tool")
    schema = schemas[decision.tool]
    unknown = sorted(set(decision.arguments) - set(schema))
    if unknown:
        raise GuardrailRefusal(TOOL, f"{decision.tool} takes no argument {', '.join(unknown)}")
    arguments = {}
    for name, (kind, required, default) in schema.items():
        if name not in decision.arguments:
            if required:
                raise GuardrailRefusal(TOOL, f"{decision.tool} needs {name}")
            arguments[name] = default
            continue
        value = decision.arguments[name]
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise GuardrailRefusal(TOOL, f"{decision.tool}: {name} must be {kind.__name__}")
        arguments[name] = value
    return arguments


# ---- budget ----

def check_run_limits(state: BudgetState, settings: AgentSettings, now: datetime) -> None:
    """Steps, time and tokens: checked after every step, also one whose output another guardrail refused."""
    budgets = settings.budgets
    if state.steps > budgets.max_agent_steps:
        raise BudgetExceeded(f"the step budget ({budgets.max_agent_steps} steps) is used up")
    if now - state.started > timedelta(seconds=budgets.max_wall_clock_seconds):
        raise BudgetExceeded(f"the time budget ({budgets.max_wall_clock_seconds:g} seconds) is used up")
    if state.tokens > budgets.max_tokens:
        raise BudgetExceeded(f"the token budget ({budgets.max_tokens}) is used up")


def check_budget(state: BudgetState, decision: Decision, settings: AgentSettings, now: datetime, actions_last_hour: int, writes: bool) -> None:
    budgets = settings.budgets
    check_run_limits(state, settings, now)
    if state.seen.get(decision.signature(), 0) > budgets.max_identical_plans:
        raise BudgetExceeded(
            f"the same plan was proposed {state.seen[decision.signature()]} times (at most {budgets.max_identical_plans}): a loop"
        )
    if decision.tool != FINISH and state.tool_calls >= budgets.max_tool_calls:
        raise BudgetExceeded(f"the tool-call budget ({budgets.max_tool_calls}) is used up")
    if writes and actions_last_hour >= budgets.max_actions_per_hour:
        raise BudgetExceeded(f"the platform already ran {actions_last_hour} actions in the last hour (at most {budgets.max_actions_per_hour})")


# ---- input ----

def scan_input(texts: Iterable[tuple[str, str]], patterns: Iterable[str]) -> list[dict]:
    """Text that tries to instruct the agent. It is flagged and recorded as evidence, and never followed."""
    compiled = [re.compile(pattern, re.IGNORECASE) for pattern in patterns]
    flags = []
    for record_id, text in texts:
        for pattern in compiled:
            match = pattern.search(text or "")
            if match:
                start = max(0, match.start() - 40)
                flags.append({"record_id": record_id, "pattern": pattern.pattern, "excerpt": text[start : match.end() + 40]})
                break
    return flags
