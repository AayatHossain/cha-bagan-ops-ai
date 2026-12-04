"""A simulated cluster: the live values of mesh objects, and the telemetry that follows an action.

No real cluster is touched. Implements the Remediation port (read and set a
field of an object) and the Aftermath port (the next window of requests after
an action). Every window it produces is stored as a dataset with the reading
"simulated", so it is never confused with replayed telemetry.
"""
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from chabagan.adapters.sqlite_store import SqliteMetricsStore
from chabagan.core.attribution.finding import CANARY
from chabagan.core.model import Dataset, DatasetContents, RequestObservation

SIMULATED = "simulated"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS cluster_state (
    dataset_id TEXT NOT NULL,
    target     TEXT NOT NULL,   -- "Kind/name" of the object
    field      TEXT NOT NULL,
    value      TEXT NOT NULL,
    PRIMARY KEY (dataset_id, target, field)
);
"""


class SimulatedCluster:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        self._store = SqliteMetricsStore(database_path)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    # ---- Remediation port ----

    def current_value(self, dataset_id: str, target: str, field: str) -> str | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM cluster_state WHERE dataset_id = ? AND target = ? AND field = ?", (dataset_id, target, field)
            ).fetchone()
        return row[0] if row else None

    def set_value(self, dataset_id: str, target: str, field: str, value: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO cluster_state VALUES (?, ?, ?, ?) "
                "ON CONFLICT(dataset_id, target, field) DO UPDATE SET value = excluded.value",
                (dataset_id, target, field, value),
            )

    def clear_for_demo(self) -> None:
        """Put every object back to its replayed value. Only the demo reset calls this."""
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM cluster_state")

    # ---- Aftermath port ----

    def next_window(self, source_dataset_id: str, label: str, healed: str | None) -> str:
        """The same traffic one window later. Failures the action removed come back as successes."""
        source = self._store.get_dataset(source_dataset_id)
        length = source.window_end - source.window_start
        window = Dataset(
            id=f"{SIMULATED}/{source.scenario}-{label}",
            scenario=source.scenario,
            reading=SIMULATED,
            title=f"After the action: {source.title}",
            window_start=source.window_end,
            window_end=source.window_end + length,
        )
        requests = [
            _after(request, length, label, healed)
            for request in self._source_requests(source)
            if not (healed and request.attempt_number > 1)  # a request that now succeeds is not retried
        ]
        services = self._store.service_directory(source_dataset_id)
        self._store.replace_dataset(DatasetContents(dataset=window, requests=requests, services=services))
        return window.id

    def _source_requests(self, source: Dataset) -> list[RequestObservation]:
        return [
            request
            for service in self._store.request_counts(source.id)
            for request in self._store.request_observations(source.id, service, datetime.min.replace(tzinfo=source.window_start.tzinfo), source.window_end)
        ]

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=10)


def _after(request: RequestObservation, length, label: str, healed: str | None) -> RequestObservation:
    """One request moved into the next window, healed when the action removed its failure."""
    moved = replace(request, id=f"{request.id}~{label}", timestamp=request.timestamp + length)
    if healed == CANARY and request.is_canary:
        return replace(moved, is_canary=False, outcome="success")  # the canary's share now goes to the healthy subset
    if healed and healed != CANARY and request.failed and not request.is_canary and not request.mesh_rejected:
        return replace(moved, outcome="success")
    return moved
