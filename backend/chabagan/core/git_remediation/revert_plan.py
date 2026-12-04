"""The smallest Git change that undoes a cause: field by field, never a whole-commit or whole-file revert.

A plain revert of the cause commit would also rewrite lines that later
commits changed on the same object; when one of them is a declared emergency
that is exactly what must not happen. So only the fields the cause set are
put back, and every later change on the object is kept and named.
"""
import re
from dataclasses import dataclass
from typing import Sequence

from chabagan.core.model import ChangeRecord, ConfigRevision


class PlanError(Exception):
    """The cause cannot be reverted through Git (unknown commit, or no field it set can be put back)."""


@dataclass(frozen=True)
class FieldRevert:
    field: str
    live_value: str  # the value the cause set
    restore_value: str  # the value before the cause


@dataclass(frozen=True)
class KeptChange:
    commit: str
    field: str
    value: str
    author: str
    message: str
    emergency: bool
    change_record: str | None  # the change-management record an emergency is tied to


@dataclass(frozen=True)
class RevertPlan:
    cause_commit: str
    target: str  # "Kind/name"
    repository: str
    path: str
    edits: tuple[FieldRevert, ...]
    kept: tuple[KeptChange, ...]
    skipped: tuple[tuple[str, str], ...]  # (field, why it is not put back)
    plain_revert_risk: str | None  # what a plain revert of the commit would also undo


def plan_field_revert(
    cause_commit: str, revisions: Sequence[ConfigRevision], changes: Sequence[ChangeRecord], emergency_pattern: str
) -> RevertPlan:
    caused = [item for item in revisions if item.commit_sha == cause_commit]
    if not caused:
        raise PlanError(f"no Git revision of commit {cause_commit} is in the change history")
    first = caused[0]
    later = sorted(
        (item for item in revisions
         if item.path == first.path and item.commit_sha != cause_commit and item.committed_at > first.committed_at),
        key=lambda item: item.committed_at,
    )
    records = {change.id: change for change in changes}
    changed_again = {item.field: item for item in later}
    edits = tuple(FieldRevert(item.field, item.current_value, item.previous_value) for item in caused if item.field not in changed_again)
    skipped = tuple(
        (item.field, f"{changed_again[item.field].commit_sha} changed it again later; a person decides its value")
        for item in caused
        if item.field in changed_again
    )
    if not edits:
        raise PlanError(f"every field {cause_commit} set was changed again later; there is nothing to put back safely")
    kept = tuple(_kept(item, records.get(item.commit_sha), emergency_pattern) for item in later)
    return RevertPlan(
        cause_commit=cause_commit,
        target=f"{first.object_kind}/{first.object_name}",
        repository=first.repository,
        path=first.path,
        edits=edits,
        kept=kept,
        skipped=skipped,
        plain_revert_risk=_plain_revert_risk(cause_commit, first.path, kept),
    )


def _kept(revision: ConfigRevision, record: ChangeRecord | None, emergency_pattern: str) -> KeptChange:
    details = dict(record.details) if record else {}
    emergency = revision.is_emergency or bool(details.get("is_emergency")) or bool(re.search(emergency_pattern, revision.message))
    return KeptChange(
        commit=revision.commit_sha,
        field=revision.field,
        value=revision.current_value,
        author=revision.author,
        message=revision.message,
        emergency=emergency,
        change_record=details.get("change_record"),
    )


def _plain_revert_risk(cause_commit: str, path: str, kept: tuple[KeptChange, ...]) -> str | None:
    if not kept:
        return None
    named = "; ".join(
        f"{item.commit} ({'EMERGENCY, ' if item.emergency else ''}{item.change_record + ', ' if item.change_record else ''}{item.field} = {item.value})"
        for item in kept
    )
    return (
        f"A plain revert of {cause_commit} rewrites {path}, which later commits changed too: {named}. "
        "It would conflict with them or undo them, so only the fields the cause set are put back."
    )
