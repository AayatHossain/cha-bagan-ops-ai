"""One action as a Command: an idempotency key, a precondition, an execute step and an undo step.

The precondition reads the live value first. If it already holds the new value,
the action was applied before (for example by a worker that stopped before it
could record it), and it is not applied again.
"""
from dataclasses import dataclass, field

from chabagan.core.ports import Remediation

APPLIED = "applied"  # the cluster was changed
ALREADY_APPLIED = "already_applied"  # the cluster already held the new values; nothing was changed
NOTHING_TO_CHANGE = "nothing_to_change"  # the action changes no object (a retry of failed requests is simulated)
PRECONDITION_FAILED = "precondition_failed"  # the live value is not what the plan saw; nothing was changed


@dataclass(frozen=True)
class Result:
    outcome: str
    before: dict[str, str] = field(default_factory=dict)
    after: dict[str, str] = field(default_factory=dict)
    detail: str = ""

    @property
    def failed(self) -> bool:
        return self.outcome == PRECONDITION_FAILED

    def record(self) -> dict:
        return {"outcome": self.outcome, "before": self.before, "after": self.after, "detail": self.detail}


@dataclass(frozen=True)
class ActionCommand:
    key: str
    dataset_id: str
    action: dict  # the plan's action record: target and edits

    @property
    def edits(self) -> list[dict]:
        return list(self.action.get("edits") or [])

    def run(self, cluster: Remediation) -> Result:
        """Check the precondition, then execute. Never applies an effect twice."""
        if not self.action.get("target") or not self.edits:
            return Result(NOTHING_TO_CHANGE, detail=f"{self.action['title']}: simulated, no object changes.")
        before = self._live_values(cluster)
        if all(before[edit["field"]] == edit["new_value"] for edit in self.edits):
            return Result(ALREADY_APPLIED, before, before, "The cluster already held the new values; nothing was applied again.")
        unexpected = [edit for edit in self.edits if before[edit["field"]] != edit["current_value"]]
        if unexpected:
            detail = "; ".join(
                f"{edit['field']} is {before[edit['field']]}, the plan expected {edit['current_value']}" for edit in unexpected
            )
            return Result(PRECONDITION_FAILED, before, before, f"Not applied: {detail}.")
        self.execute(cluster)
        return Result(APPLIED, before, self._live_values(cluster), "Applied to the simulated cluster.")

    def execute(self, cluster: Remediation) -> None:
        for edit in self.edits:
            cluster.set_value(self.dataset_id, self.action["target"], edit["field"], edit["new_value"])

    def undo(self, cluster: Remediation) -> None:
        """Put back the values the plan saw. Used to reverse an action (the reversibility the plan promised)."""
        for edit in self.edits:
            cluster.set_value(self.dataset_id, self.action["target"], edit["field"], edit["current_value"])

    def _live_values(self, cluster: Remediation) -> dict[str, str]:
        """The value each field holds now. A field never changed by an action still holds what the plan saw."""
        return {
            edit["field"]: cluster.current_value(self.dataset_id, self.action["target"], edit["field"]) or edit["current_value"]
            for edit in self.edits
        }
