"""A Saga: steps run in order; a step can wait (for a person or for a sync); if one fails, every
completed step's undo runs in reverse order, so the system is left as it was before the Saga began.

The state is plain data, so it can be saved between steps and resumed later.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Sequence

PENDING, DONE, WAITING, FAILED, UNDONE = "pending", "done", "waiting", "failed", "undone"
RUNNING, COMPLETED, COMPENSATED = "running", "completed", "compensated"


@dataclass(frozen=True)
class StepResult:
    status: str  # DONE, WAITING or FAILED
    detail: str
    data: dict = field(default_factory=dict)  # facts later steps need (the pull request, the merge commit)


@dataclass(frozen=True)
class SagaStep:
    name: str
    run: Callable[[dict], StepResult]
    undo: Callable[[dict], str] | None = None  # None: the step changes nothing that needs undoing


def new_state(saga_id: str, steps: Sequence[SagaStep], context: dict) -> dict:
    return {
        "id": saga_id,
        "status": RUNNING,
        "context": dict(context),
        "steps": [{"name": step.name, "status": PENDING, "detail": "", "at": None} for step in steps],
    }


def advance(steps: Sequence[SagaStep], state: dict, now: datetime) -> dict:
    """Run every step not yet done, until one waits, fails, or the Saga completes."""
    if state["status"] in (COMPLETED, COMPENSATED):
        return state
    for index, step in enumerate(steps):
        record = state["steps"][index]
        if record["status"] == DONE:
            continue
        result = step.run(state["context"])
        state["context"].update(result.data)
        record.update(status=result.status, detail=result.detail, at=now.isoformat())
        if result.status == WAITING:
            state["status"] = WAITING
            return state
        if result.status == FAILED:
            return compensate(steps, state, index, now)
    state["status"] = COMPLETED
    return state


def fail(steps: Sequence[SagaStep], state: dict, step_name: str, reason: str, now: datetime) -> dict:
    """A step found to have failed after the fact (for example a verification): undo what was done."""
    index = next(position for position, step in enumerate(steps) if step.name == step_name)
    state["steps"][index].update(status=FAILED, detail=reason, at=now.isoformat())
    return compensate(steps, state, index, now)


def compensate(steps: Sequence[SagaStep], state: dict, failed_index: int, now: datetime) -> dict:
    for index in reversed(range(failed_index)):
        record, step = state["steps"][index], steps[index]
        if record["status"] == DONE and step.undo is not None:
            record.update(status=UNDONE, detail=step.undo(state["context"]), at=now.isoformat())
    state["status"] = COMPENSATED
    return state
