"""Is the cause gone? Every field the causing change set has been put back, and the change is live in the cluster.

A change made in Git is live only once a GitOps controller synced it; a change made
straight on the cluster (kubectl, a feature flag) is live when it is made, but a later
GitOps sync puts back whatever Git holds. While Git still holds the cause's values,
such a direct fix is undone at the next sync and the cause is not removed.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Sequence

from chabagan.core.model import ChangeRecord

GIT, GITOPS = "git", "gitops"


@dataclass(frozen=True)
class CauseRemoval:
    removed: bool
    cause: str  # the change that caused the failure
    target: str
    fields: tuple[dict, ...]  # field, the value the cause set, the value now
    by: str | None = None  # the change that put the values back
    by_actor: str | None = None
    merged_by: str | None = None
    removed_at: datetime | None = None
    synced_at: datetime | None = None  # when the removal became live in the cluster
    synced_by: str | None = None  # the controller event that applied it
    undone_by: str | None = None  # a later GitOps sync that put the cause's values back
    note: str = ""

    def record(self) -> dict:
        record = asdict(self)
        for key in ("removed_at", "synced_at"):
            record[key] = record[key].isoformat() if record[key] else None
        record["fields"] = list(self.fields)
        return record


def find_removal(cause: dict, changes: Sequence[ChangeRecord]) -> CauseRemoval:
    """Read the change history after the cause: the latest value of each field it set, and when that went live."""
    target, cause_at = cause["object"], datetime.fromisoformat(cause["committed_at"])
    later = sorted((item for item in changes if item.at > cause_at and item.target == target and item.field), key=lambda item: item.at)
    fields, undoing = [], []
    for field in cause["fields"]:
        last = next((item for item in reversed(later) if item.field == field["field"]), None)
        now = last.current if last else field["current_value"]
        fields.append({"field": field["field"], "cause_set": field["current_value"], "now": now})
        if last is not None and now != field["current_value"]:
            undoing.append(last)
    base = {"cause": cause["change_event"], "target": target, "fields": tuple(fields)}
    if len(undoing) < len(cause["fields"]):
        still = ", ".join(f"{item['field']} = {item['now']}" for item in fields if item["now"] == item["cause_set"])
        return CauseRemoval(False, **base, note=f"Not removed: {target} still holds the values {cause['change_event']} set ({still}).")

    removal = max(undoing, key=lambda item: item.at)
    synced = _sync_of(removal, changes)
    found = {**base, "by": removal.id, "by_actor": removal.actor, "merged_by": removal.details.get("merged_by"),
             "removed_at": removal.at}
    if removal.source == GIT and synced is None:
        return CauseRemoval(False, **found, note=f"{removal.id} puts the values back in Git, but no controller has synced it yet.")
    synced_at, synced_by = (synced.at, f"{synced.actor} ({synced.id})") if synced else (removal.at, removal.source)
    reapplied = None if removal.source == GIT or _git_undoes(cause, later) else _next_sync(removal, cause, changes)
    if reapplied is not None:
        return CauseRemoval(False, **found, synced_at=synced_at, synced_by=synced_by, undone_by=f"{reapplied.actor} ({reapplied.id})",
                            note=f"Not removed: {removal.id} changed the cluster directly, and {reapplied.actor} ({reapplied.id}) "
                                 f"re-applied Git afterwards. Git still holds the values {cause['change_event']} set.")
    return CauseRemoval(True, **found, synced_at=synced_at, synced_by=synced_by,
                        note=f"Removed: {removal.id} put the values back, live since the sync.")


def _sync_of(removal: ChangeRecord, changes: Sequence[ChangeRecord]) -> ChangeRecord | None:
    """The first GitOps sync after a Git change that deployed that revision."""
    if removal.source != GIT:
        return None
    return next((item for item in sorted(changes, key=lambda item: item.at)
                 if item.source == GITOPS and item.at >= removal.at and item.current and removal.id.startswith(item.current[:7])), None)


def _git_undoes(cause: dict, later: Sequence[ChangeRecord]) -> bool:
    """A later commit in Git puts back every field the cause set."""
    commits = [item for item in later if item.source == GIT]
    for field in cause["fields"]:
        last = next((item for item in reversed(commits) if item.field == field["field"]), None)
        if last is None or last.current == field["current_value"]:
            return False
    return True


def _next_sync(removal: ChangeRecord, cause: dict, changes: Sequence[ChangeRecord]) -> ChangeRecord | None:
    """The first sync after a direct change that deploys the cause's repository: it puts back what Git holds."""
    commits = {item.id[:7] for item in changes if item.source == GIT and item.details.get("repo") == cause.get("repository")}
    return next((item for item in sorted(changes, key=lambda item: item.at) if item.source == GITOPS and item.at > removal.at
                 and (item.current or "")[:7] in commits), None)
