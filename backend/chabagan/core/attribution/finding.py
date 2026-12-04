"""The records the Attribute stage produces."""
from dataclasses import dataclass
from datetime import datetime

from chabagan.core.attribution.changes import REMEDIATION, Change, FieldChange
from chabagan.core.attribution.failure_modes import FailureMode
from chabagan.core.attribution.reasoning import Proposal
from chabagan.core.model import CanaryRoute

ATTRIBUTED = "attributed"  # an object, field, old value, new value and change event are named
NEEDS_REVIEW = "needs_review"  # the evidence does not support that, so a human is asked

# Which requests a finding is about. The first is what the SLO counts; the rest are excluded from it.
USER_VISIBLE = "user_visible"
CANARY = "canary"
MESH_SHED = "mesh_shed"
RETRIES = "retries"
UNSIZED = "unsized"  # a proposal the rules could not tie to any requests


@dataclass(frozen=True)
class Evidence:
    """One stored record a claim rests on."""

    kind: str  # "metric", "log" or "span"
    record_id: str
    shows: str
    distinguishing: bool = False  # the metric that separates this failure mode from the others
    matches_failed_count: bool = False  # a counter whose value equals the failed requests
    cited_as: str | None = None  # what the reasoner said this record shows, when it cited it


@dataclass(frozen=True)
class RuledOut:
    alternative: str
    reason: str
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class Affected:
    population: str
    failed: int
    total: int


@dataclass(frozen=True)
class Onset:
    """The failures before and after a change took effect, when that moment is inside the stored data."""

    effective_at: datetime
    in_data: bool
    failed_before: int = 0
    requests_before: int = 0
    failed_after: int = 0
    requests_after: int = 0


@dataclass(frozen=True)
class Cause:
    change: Change
    fields: tuple[FieldChange, ...]  # the fields of the change that explain the failure
    onset: Onset
    target_confirmed: bool  # a label or a log ties the object to the failing call path

    @property
    def label(self) -> str:
        change = self.change
        return f"the {change.id} remediation" if change.kind == REMEDIATION else f"commit {change.id}"


@dataclass(frozen=True)
class Check:
    """One rule check applied to a reasoner's proposal."""

    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class Finding:
    """One failure seen in the evidence, with the cause the platform attributes or its reason for declining."""

    mode: FailureMode | None  # None: failures with no evidence of how they failed
    caller: str | None
    upstream: str | None
    subset: str | None
    pod: str | None
    canary_route: CanaryRoute | None
    affected: Affected
    verdict: str
    cause: Cause | None
    candidates: tuple[Cause, ...]  # several changes fit: a human chooses
    evidence: tuple[Evidence, ...]
    ruled_out: tuple[RuledOut, ...]
    unknowns: tuple[str, ...]
    review_reason: str | None
    missing: tuple[str, ...]  # the evidence that would be needed to name a cause
    summary: str
    # The reasoning step: what was proposed, and how the rules checked it.
    proposal: Proposal | None = None
    checks: tuple[Check, ...] = ()

    @property
    def attributed(self) -> bool:
        return self.verdict == ATTRIBUTED
