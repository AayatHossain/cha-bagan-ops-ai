"""The recovery ladder (statement R4), least invasive first, and the actions a plan is made of.

Every action carries the three classifications the statement asks for: an
idempotency class, a reversibility assessment and a blast radius.
"""
from dataclasses import asdict, dataclass, field

RETRY = "retry_with_backoff"
REFRESH = "refresh"
CIRCUIT_BREAK = "circuit_break"
SHED_LOAD = "shed_load"
FALL_BACK = "fall_back"
ROLL_BACK = "roll_back"
QUARANTINE = "quarantine"
ESCALATE = "escalate"

# The ladder in order. An action's level is its place here.
LADDER = (
    (RETRY, "Retry with backoff"),
    (REFRESH, "Refresh"),
    (CIRCUIT_BREAK, "Circuit-break"),
    (SHED_LOAD, "Shed load"),
    (FALL_BACK, "Fall back"),
    (ROLL_BACK, "Roll back"),
    (QUARANTINE, "Quarantine"),
    (ESCALATE, "Escalate to a human"),
)
LEVELS = {step: index + 1 for index, (step, _title) in enumerate(LADDER)}
STEP_TITLES = dict(LADDER)

IDEMPOTENT = "idempotent"
NON_IDEMPOTENT = "non-idempotent"
IRREVERSIBLE = "irreversible"


def subset_weight_field(subset: str) -> str:
    """The field a fall-back edits on a canary route; the recovery check reads the same name."""
    return f"weight of subset {subset}"


@dataclass(frozen=True)
class FieldEdit:
    field: str
    current_value: str
    new_value: str


@dataclass(frozen=True)
class Action:
    id: str
    step: str  # a step of the ladder
    title: str
    why: str  # why this action fits the failure
    target: str | None  # "Kind/name" of the object it changes; None when it changes no object
    repository: str | None  # where the target's manifest lives, when known
    edits: tuple[FieldEdit, ...]
    idempotency: str  # IDEMPOTENT, NON_IDEMPOTENT or IRREVERSIBLE
    reversible: bool
    reversibility: str  # how it is undone, or why it cannot be
    blast_radius: str  # a scope from impact.blast_radius, or "none"
    blast_radius_detail: str

    @property
    def level(self) -> int:
        return LEVELS[self.step]

    @property
    def changes_an_object(self) -> bool:
        return self.target is not None

    def record(self) -> dict:
        return {**asdict(self), "level": self.level, "step_title": STEP_TITLES[self.step]}


@dataclass(frozen=True)
class Plan:
    id: str
    actions: tuple[Action, ...]  # ordered by ladder level
    notes: tuple[str, ...] = ()  # actions considered and not proposed, with the reason
    escalate_reason: str | None = None  # set when automatic handling should stop at once
    intent: dict | None = field(default=None)  # the model's reading of the change's intent, if any
