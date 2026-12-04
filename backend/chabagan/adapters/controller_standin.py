"""A stand-in for a self-healing GitOps controller (Argo CD self-heal, a Flux reconcile). Simulated, never a real cluster.

On each reconcile it compares the simulated cluster with what Git holds and
puts Git's value back on every field that drifted, as a real self-healing
controller does. Each write is kept with the controller's name and time: the
same evidence a Kubernetes audit log or a GitOps sync event gives. Alert 3
(statement 14B) reads these writes; it never guesses.
"""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.core.model import ConfigRevision
from chabagan.core.self_watch.reverts import ClusterWrite

_SCHEMA = """
CREATE TABLE IF NOT EXISTS controller_writes (
    dataset_id TEXT NOT NULL,
    target     TEXT NOT NULL,   -- "Kind/name" of the object
    field      TEXT NOT NULL,
    value      TEXT NOT NULL,
    writer     TEXT NOT NULL,   -- the controller's name
    at         TEXT NOT NULL
);
"""


class ControllerStandIn:
    def __init__(self, database_path: Path, cluster: SimulatedCluster):
        self._path = Path(database_path)
        self._cluster = cluster
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    def reconcile(self, dataset_id: str, controller: str, desired: dict[tuple[str, str], str], at: datetime | None = None) -> list[ClusterWrite]:
        """Put the desired (Git) value back on every field whose live value differs. Returns the writes made."""
        at = at or datetime.now(timezone.utc)
        writes = []
        for (target, field), value in sorted(desired.items()):
            live = self._cluster.current_value(dataset_id, target, field)
            if live is None or live == value:  # never changed out of band: the object already matches Git
                continue
            self._cluster.set_value(dataset_id, target, field, value)
            writes.append(ClusterWrite(dataset_id, target, field, value, controller, at, self_healing=True))
        with closing(self._connect()) as connection, connection:
            connection.executemany("INSERT INTO controller_writes VALUES (?, ?, ?, ?, ?, ?)", [_row(write) for write in writes])
        return writes

    def writes(self) -> list[ClusterWrite]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM controller_writes ORDER BY at").fetchall()
        return [ClusterWrite(row[0], row[1], row[2], row[3], row[4], datetime.fromisoformat(row[5]), self_healing=True) for row in rows]

    def clear_for_demo(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM controller_writes")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=10)


def git_values(revisions: Sequence[ConfigRevision]) -> dict[tuple[str, str], str]:
    """What Git holds now for each field: the newest committed value, keyed as the cluster keys it ("Kind/name", field)."""
    values: dict[tuple[str, str], str] = {}
    for revision in sorted(revisions, key=lambda item: item.committed_at):
        values[(f"{revision.object_kind}/{revision.object_name}", revision.field)] = revision.current_value
    return values


def desired_state(revisions: Sequence[ConfigRevision], executions: Sequence[dict], fix_in_git: bool) -> dict[tuple[str, str], str]:
    """What the controller applies: Git as it is, or Git once the platform's fix has landed there (simulated)."""
    desired = git_values(revisions)
    if fix_in_git:
        for execution in executions:
            for field, value in (execution.get("after") or {}).items():
                if execution.get("target"):
                    desired[(execution["target"], field)] = value
    return desired


def _row(write: ClusterWrite) -> tuple:
    return (write.dataset_id, write.target, write.field, write.value, write.writer, write.at.astimezone(timezone.utc).isoformat())
