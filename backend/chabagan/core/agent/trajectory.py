"""An agent run and its trajectory: every step, kept so the run can be replayed step by step (statement R15)."""
from dataclasses import asdict, dataclass, field
from datetime import datetime

QUEUED, RUNNING, FINISHED, STOPPED, ESCALATED = "queued", "running", "finished", "stopped", "escalated"
OK, REJECTED, FAILED = "ok", "rejected", "failed"  # a step's outcome: the tool ran, a guardrail refused it, the tool refused


@dataclass(frozen=True)
class AgentRun:
    id: str
    incident_id: str
    policy: str
    status: str
    started_by: str
    created_at: datetime
    ended_at: datetime | None = None
    stop_reason: str | None = None
    stop_requested_by: str | None = None  # a person who took the run over

    def record(self) -> dict:
        return {**asdict(self), "created_at": self.created_at.isoformat(), "ended_at": self.ended_at.isoformat() if self.ended_at else None}


@dataclass(frozen=True)
class AgentStep:
    run_id: str
    number: int
    at: datetime
    input_digest: str  # a fingerprint of what the agent saw before choosing
    reasoning: str  # the policy's short summary of why
    tool: str | None
    arguments: dict
    result: dict
    guardrails: list[dict] = field(default_factory=list)  # every layer's decision on this step
    outcome: str = OK
    duration_ms: int = 0
    tokens: int = 0

    def record(self) -> dict:
        return {**asdict(self), "at": self.at.isoformat()}
