"""The reasoning step of attribution: read the evidence and propose causes.

A reasoner (a language model, or the rule reader) only proposes. Nothing it
says becomes a finding until the checks in review.py have passed, so a wrong
or invented answer ends in review, never in an attributed cause.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from chabagan.core.attribution.changes import Change
from chabagan.core.model import CanaryRoute, LogLine, MetricSeries, TraceSpan

# How a reasoner may read the intent behind a change. It is advice for the
# operator; the safety rules never rely on it.
INTENT_READINGS = ("deliberate_mitigation", "routine_change", "automated_rollout", "likely_mistake", "unclear")


# What a reasoner answers when records show failures it cannot match to a failure mode.
UNKNOWN_MODE = "unknown"


class ReasoningUnavailable(Exception):
    """The reasoner could not produce a usable answer: no key, a timeout, an error, or malformed output."""


@dataclass(frozen=True)
class TrafficFacts:
    """The request counts of the service, so a reasoner can size each failure."""

    total_requests: int
    failed_requests: int
    user_visible_requests: int
    user_visible_failed: int
    canary_requests: int
    canary_failed: int
    shed_by_mesh: int
    retried_attempts: int
    failed_first_attempts: int


@dataclass(frozen=True)
class EvidencePacket:
    """Everything a reasoner is given about one service."""

    service: str
    measured_at: str
    evaluated_at: datetime
    traffic: TrafficFacts
    services: Sequence[str]
    metrics: Sequence[MetricSeries]
    logs: Sequence[LogLine]
    spans: Sequence[TraceSpan]
    changes: Sequence[Change]
    canary_routes: Sequence[CanaryRoute]


@dataclass(frozen=True)
class Citation:
    record_id: str
    shows: str


@dataclass(frozen=True)
class ProposedField:
    field: str
    previous_value: str
    current_value: str


@dataclass(frozen=True)
class ProposedCause:
    object_kind: str
    object_name: str
    change_event: str
    fields: tuple[ProposedField, ...]


@dataclass(frozen=True)
class ProposedRuledOut:
    alternative: str
    reason: str
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Intent:
    reading: str  # one of INTENT_READINGS
    reason: str


@dataclass(frozen=True)
class Proposal:
    """One failure as the reasoner read it. Unchecked."""

    failure_mode: str
    caller: str | None
    upstream: str | None
    subset: str | None
    pod: str | None
    verdict: str
    cause: ProposedCause | None
    citations: tuple[Citation, ...]
    narrative: str
    ruled_out: tuple[ProposedRuledOut, ...] = ()
    intent: Intent | None = None
    unknowns: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReasoningTrace:
    """What went in and what came out, kept so the step can be inspected."""

    reasoner: str  # "model" or "rules"
    model: str | None
    request: str
    response: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    cached: bool = False


@dataclass(frozen=True)
class ReasoningResult:
    proposals: tuple[Proposal, ...]
    trace: ReasoningTrace
