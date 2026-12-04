"""Who chooses the agent's next tool. The choice is only a proposal: the guardrails check it before anything runs.

Three policies plug in here: the rules (no model cost), a language model, and a
replay of the organizers' faulty model outputs (scenario R). All three answer
with raw text, which the output guardrail reads the same way.
"""
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Protocol


class PolicyUnavailable(Exception):
    """The policy cannot answer (for example the model is down). The run stops and waits for a person."""


@dataclass(frozen=True)
class AgentView:
    """What the agent sees before each step. Evidence text reaches it only through tool results."""

    incident_id: str
    status: str
    cause_state: str
    cause: dict | None
    review_reason: str | None
    plan_id: str | None
    actions: list[dict]  # id, step, title, state (now), autonomy level, ran
    recovered: bool
    lead_trace_hint: str | None  # a span the lead finding cites, to start reading a trace from
    steps: list[dict] = field(default_factory=list)  # tool, arguments, outcome and a short result, so far in this run

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, default=str).encode()).hexdigest()[:16]

    def used(self, tool: str) -> bool:
        return any(step["tool"] == tool and step["outcome"] == "ok" for step in self.steps)


@dataclass(frozen=True)
class PolicyAnswer:
    raw: str  # the decision as text: {"tool", "arguments", "reasoning", "evidence"}
    tokens: int = 0
    model: str | None = None


class AgentPolicy(Protocol):
    name: str

    def next_step(self, view: AgentView, tools: list[dict]) -> PolicyAnswer: ...
