"""What changed: commits and remediations, as one list the attribution can search.

A cause is chosen by how the failure works (which fields can produce the
failure mode, and in which direction), not by which change is the newest.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from chabagan.core.attribution.failure_modes import HIGHER, LOWER, FailureMode
from chabagan.core.attribution.signals import is_error_level
from chabagan.core.model import ConfigRevision, LogLine, RemediationAttempt

COMMIT = "commit"
REMEDIATION = "remediation"


@dataclass(frozen=True)
class FieldChange:
    field: str
    previous_value: str
    current_value: str
    revision_id: str | None  # None when the change was made outside Git

    @property
    def leaf(self) -> str:
        """The last part of the field path: 'maxConnections'."""
        return self.field.rpartition(".")[2]


@dataclass(frozen=True)
class Change:
    """One change event on one control-plane object, with every field it touched."""

    kind: str  # COMMIT or REMEDIATION
    id: str  # the commit sha, or the remediation action
    object_kind: str
    object_name: str
    repository: str | None
    path: str | None
    author: str | None
    message: str
    is_emergency: bool
    committed_at: datetime
    merged_at: datetime | None
    synced_at: datetime | None
    fields: tuple[FieldChange, ...]

    @property
    def object_ref(self) -> str:
        return f"{self.object_kind}/{self.object_name}"

    @property
    def effective_at(self) -> datetime:
        """When the running cluster got the value: the sync, else the merge, else the commit."""
        return self.synced_at or self.merged_at or self.committed_at


def build_changes(revisions: Sequence[ConfigRevision], attempts: Sequence[RemediationAttempt]) -> list[Change]:
    """Every change event, oldest first."""
    commits = _commits(revisions)
    remediations = [_remediation(attempt, commits) for attempt in attempts]
    return sorted([*commits, *remediations], key=lambda change: change.effective_at)


def live_changes(changes: Sequence[Change], at: datetime) -> list[Change]:
    """The changes that set the value a field holds at the given time."""
    live = []
    for change in changes:
        if change.effective_at <= at and any(_later(changes, change, field, at) is None for field in change.fields):
            live.append(change)
    return live


def replaced_changes(changes: Sequence[Change], cause: Change) -> list[Change]:
    """Earlier changes to the same object and fields, whose values the cause replaced."""
    fields = {field.field for field in cause.fields}
    return [
        other
        for other in changes
        if other is not cause
        and other.object_ref == cause.object_ref
        and other.effective_at <= cause.effective_at
        and fields & {field.field for field in other.fields}
    ]


def fields_producing(change: Change, mode: FailureMode, subset: str | None) -> tuple[FieldChange, ...]:
    """The fields of a change that can produce the failure mode.

    The field must belong to the mode (a retry setting cannot overflow a
    connection pool), a numeric value must have moved the harmful way, and a
    failure on one subset needs a change that names that subset.
    """
    if subset and subset not in f"{change.object_name} {' '.join(field.field for field in change.fields)}":
        return ()
    return tuple(
        field
        for field in change.fields
        if any(fragment.lower() in field.field.lower() for fragment in mode.config_fields)
        and moved_the_harmful_way(field, mode)
    )


def fitting_changes(
    mode: FailureMode,
    subset: str | None,
    on_path: set[str],
    live: Sequence[Change],
    logs: Sequence[LogLine],
    services: Sequence[str],
) -> tuple[list[tuple[Change, tuple[FieldChange, ...]]], list[tuple[Change, str]]]:
    """The live changes that can produce a failure mode on a call path.

    Returns the fitting changes with the fields that explain the failure, and
    the changes that would fit but are named after a service off the path.
    """
    path_logs = [line for line in logs if line.service in on_path]
    fitting, off_path = [], []
    for change in live:
        # Either the field belongs to the mode, or an error log on the path names the field and its new value.
        named = [field for field, _line in fields_named_in_logs(change, path_logs)]
        fields = fields_producing(change, mode, subset) or tuple(dict.fromkeys(named))
        if not fields:
            continue
        target = target_service(change.object_name, services)
        if target and target not in on_path:
            off_path.append((change, target))
        else:
            fitting.append((change, fields))
    return fitting, off_path


def moved_the_harmful_way(field: FieldChange, mode: FailureMode) -> bool:
    try:
        before, after = float(field.previous_value), float(field.current_value)
    except ValueError:
        return True  # not a number, so direction says nothing
    if mode.worse_when == LOWER:
        return after < before
    if mode.worse_when == HIGHER:
        return after > before
    return True


def fields_named_in_logs(change: Change, logs: Sequence[LogLine]) -> list[tuple[FieldChange, LogLine]]:
    """Error logs that state a changed field with its new value, for example 'maxConnections=0'."""
    named = []
    for field in change.fields:
        pattern = re.compile(rf"\b{re.escape(field.leaf)}\s*[=:]\s*\"?{re.escape(field.current_value)}\"?(?![\w.])")
        named.extend((field, line) for line in logs if is_error_level(line) and pattern.search(line.text))
    return named


def target_service(object_name: str, services: Sequence[str]) -> str | None:
    """The service a control-plane object is named after, if any.

    Only an exact name, or the name plus a suffix ('ledger-service-canary'),
    counts. Similar names do not: 'fx-rates-cache' is never 'fx-rates-service'.
    """
    matches = [service for service in services if object_name == service or object_name.startswith(f"{service}-")]
    return max(matches, key=len, default=None)


def _commits(revisions: Sequence[ConfigRevision]) -> list[Change]:
    grouped: dict[tuple[str, str, str], list[ConfigRevision]] = {}
    for revision in revisions:
        grouped.setdefault((revision.commit_sha, revision.object_kind, revision.object_name), []).append(revision)
    return [
        Change(
            kind=COMMIT,
            id=first.commit_sha,
            object_kind=first.object_kind,
            object_name=first.object_name,
            repository=first.repository,
            path=first.path,
            author=first.author,
            message=first.message,
            is_emergency=first.is_emergency,
            committed_at=first.committed_at,
            merged_at=first.merged_at,
            synced_at=first.synced_at,
            fields=tuple(
                FieldChange(r.field, r.previous_value, r.current_value, revision_id=r.id) for r in group
            ),
        )
        for group in grouped.values()
        for first in [group[0]]
    ]


def _remediation(attempt: RemediationAttempt, commits: Sequence[Change]) -> Change:
    """A remediation as a change event. A rollback undoes the latest commit on
    its target, so its fields are that commit's fields with the values swapped."""
    object_kind, _, object_name = attempt.target.partition("/")
    earlier = [c for c in commits if c.object_ref == attempt.target and c.effective_at <= attempt.at]
    undone = max(earlier, key=lambda change: change.effective_at, default=None)
    fields = ()
    if undone:
        fields = tuple(
            FieldChange(field.field, previous_value=field.current_value, current_value=attempt.applied_value, revision_id=None)
            for field in undone.fields
            if field.previous_value == attempt.applied_value or len(undone.fields) == 1
        )
    return Change(
        kind=REMEDIATION,
        id=attempt.action,
        object_kind=object_kind,
        object_name=object_name,
        repository=None,
        path=undone.path if undone else None,
        author=None,
        message=attempt.note,
        is_emergency=False,
        committed_at=attempt.at,
        merged_at=None,
        synced_at=None,
        fields=fields,
    )


def _later(changes: Sequence[Change], change: Change, field: FieldChange, at: datetime) -> Change | None:
    """A later change, already in effect, to the same field of the same object."""
    for other in changes:
        if (
            other is not change
            and other.object_ref == change.object_ref
            and change.effective_at < other.effective_at <= at
            and any(theirs.field == field.field for theirs in other.fields)
        ):
            return other
    return None
