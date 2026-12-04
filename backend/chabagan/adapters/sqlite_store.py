"""SQLite storage for replayed telemetry. Implements the MetricsQuery port.

Timestamps are stored as ISO 8601 text in UTC. Every value has the same
format, so comparing the text compares the times.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from chabagan.core.model import CounterSeries, Dataset, DatasetContents, MetricSeries, RequestObservation, ServiceEntry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets (
    id           TEXT PRIMARY KEY,
    scenario     TEXT NOT NULL,
    reading      TEXT NOT NULL,
    title        TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS request_observations (
    dataset_id     TEXT NOT NULL REFERENCES datasets(id),
    id             TEXT NOT NULL,
    timestamp      TEXT NOT NULL,
    route          TEXT NOT NULL,
    service        TEXT NOT NULL,
    outcome        TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    is_canary      INTEGER NOT NULL,
    mesh_rejected  INTEGER NOT NULL,
    latency_ms     INTEGER NOT NULL,
    PRIMARY KEY (dataset_id, id)
);
CREATE INDEX IF NOT EXISTS idx_requests_by_time
    ON request_observations (dataset_id, service, timestamp);
CREATE TABLE IF NOT EXISTS metric_series (
    dataset_id   TEXT NOT NULL REFERENCES datasets(id),
    id           TEXT NOT NULL,
    name         TEXT NOT NULL,
    labels       TEXT NOT NULL,  -- a JSON object
    window_start TEXT NOT NULL,
    window_end   TEXT NOT NULL,
    value        REAL NOT NULL,
    PRIMARY KEY (dataset_id, id)
);
CREATE TABLE IF NOT EXISTS counter_series (
    dataset_id   TEXT NOT NULL,
    id           TEXT NOT NULL,
    name         TEXT NOT NULL,
    labels       TEXT NOT NULL,  -- a JSON object
    kind         TEXT NOT NULL,  -- counter or gauge
    start        TEXT NOT NULL,
    step_seconds INTEGER NOT NULL,
    vals         TEXT NOT NULL,  -- a JSON list; null marks a scrape gap
    PRIMARY KEY (dataset_id, id)
);
CREATE TABLE IF NOT EXISTS dataset_context (
    dataset_id TEXT PRIMARY KEY,
    context    TEXT NOT NULL      -- a JSON object: mesh mode, protocol, stats matcher, sync windows, waypoints
);
CREATE TABLE IF NOT EXISTS services (
    dataset_id TEXT NOT NULL REFERENCES datasets(id),
    id         TEXT NOT NULL,
    owner      TEXT NOT NULL,
    edge_path  INTEGER NOT NULL,
    PRIMARY KEY (dataset_id, id)
);
"""


class SqliteMetricsStore:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    def replace_dataset(self, contents: DatasetContents) -> None:
        """Store a dataset, replacing any earlier copy, so a replay never duplicates rows."""
        dataset_id = contents.dataset.id
        with closing(self._connect()) as connection, connection:
            for table in ("request_observations", "metric_series", "services", "counter_series", "dataset_context"):
                connection.execute(f"DELETE FROM {table} WHERE dataset_id = ?", (dataset_id,))
            connection.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))

            _insert_dataset(connection, contents.dataset)
            _insert_requests(connection, dataset_id, contents.requests)
            _insert_metric_series(connection, dataset_id, contents.metric_series)
            _insert_services(connection, dataset_id, contents.services)
            connection.executemany(
                "INSERT INTO counter_series VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (dataset_id, series.id, series.name, json.dumps(dict(series.labels)), series.kind, _to_text(series.start),
                     series.step_seconds, json.dumps(list(series.values)))
                    for series in contents.counter_series
                ],
            )
            connection.execute("INSERT INTO dataset_context VALUES (?, ?)", (dataset_id, json.dumps(dict(contents.context))))

    def list_datasets(self) -> list[Dataset]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM datasets ORDER BY reading DESC, scenario").fetchall()
        return [_dataset(row) for row in rows]

    def get_dataset(self, dataset_id: str) -> Dataset | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
        return _dataset(row) if row else None

    def request_observations(
        self, dataset_id: str, service: str, start: datetime, end: datetime
    ) -> list[RequestObservation]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT * FROM request_observations
                WHERE dataset_id = ? AND service = ? AND timestamp >= ? AND timestamp < ?
                ORDER BY timestamp, id
                """,
                (dataset_id, service, _to_text(start), _to_text(end)),
            ).fetchall()
        return [_request(row) for row in rows]

    def request_counts(self, dataset_id: str) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT service, COUNT(*) AS requests FROM request_observations WHERE dataset_id = ? GROUP BY service",
                (dataset_id,),
            ).fetchall()
        return {row["service"]: row["requests"] for row in rows}

    def metric_series(self, dataset_id: str) -> list[MetricSeries]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM metric_series WHERE dataset_id = ? ORDER BY rowid", (dataset_id,)
            ).fetchall()
        return [
            MetricSeries(
                id=row["id"],
                name=row["name"],
                labels=json.loads(row["labels"]),
                window_start=datetime.fromisoformat(row["window_start"]),
                window_end=datetime.fromisoformat(row["window_end"]),
                value=row["value"],
            )
            for row in rows
        ]

    def service_directory(self, dataset_id: str) -> list[ServiceEntry]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM services WHERE dataset_id = ? ORDER BY rowid", (dataset_id,)).fetchall()
        return [ServiceEntry(id=row["id"], owner=row["owner"], edge_path=bool(row["edge_path"])) for row in rows]

    def counter_series(self, dataset_id: str) -> list[CounterSeries]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM counter_series WHERE dataset_id = ? ORDER BY rowid", (dataset_id,)).fetchall()
        return [
            CounterSeries(id=row["id"], name=row["name"], labels=json.loads(row["labels"]), kind=row["kind"],
                          start=_to_time(row["start"]), step_seconds=row["step_seconds"], values=tuple(json.loads(row["vals"])))
            for row in rows
        ]

    def dataset_context(self, dataset_id: str) -> dict:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT context FROM dataset_context WHERE dataset_id = ?", (dataset_id,)).fetchone()
        return json.loads(row["context"]) if row else {}

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        return connection


def _insert_dataset(connection: sqlite3.Connection, dataset: Dataset) -> None:
    connection.execute(
        "INSERT INTO datasets VALUES (?, ?, ?, ?, ?, ?)",
        (
            dataset.id,
            dataset.scenario,
            dataset.reading,
            dataset.title,
            _to_text(dataset.window_start),
            _to_text(dataset.window_end),
        ),
    )


def _insert_requests(connection: sqlite3.Connection, dataset_id: str, requests: Iterable[RequestObservation]) -> None:
    connection.executemany(
        "INSERT INTO request_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (
                dataset_id,
                request.id,
                _to_text(request.timestamp),
                request.route,
                request.service,
                request.outcome,
                request.attempt_number,
                int(request.is_canary),
                int(request.mesh_rejected),
                request.latency_ms,
            )
            for request in requests
        ),
    )


def _insert_metric_series(connection: sqlite3.Connection, dataset_id: str, metric_series: Iterable[MetricSeries]) -> None:
    connection.executemany(
        "INSERT INTO metric_series VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            (
                dataset_id,
                series.id,
                series.name,
                json.dumps(series.labels),
                _to_text(series.window_start),
                _to_text(series.window_end),
                series.value,
            )
            for series in metric_series
        ),
    )


def _insert_services(connection: sqlite3.Connection, dataset_id: str, services: Iterable[ServiceEntry]) -> None:
    connection.executemany(
        "INSERT INTO services VALUES (?, ?, ?, ?)",
        ((dataset_id, entry.id, entry.owner, int(entry.edge_path)) for entry in services),
    )


def _to_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _to_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _dataset(row: sqlite3.Row) -> Dataset:
    return Dataset(
        id=row["id"],
        scenario=row["scenario"],
        reading=row["reading"],
        title=row["title"],
        window_start=datetime.fromisoformat(row["window_start"]),
        window_end=datetime.fromisoformat(row["window_end"]),
    )


def _request(row: sqlite3.Row) -> RequestObservation:
    return RequestObservation(
        id=row["id"],
        timestamp=datetime.fromisoformat(row["timestamp"]),
        route=row["route"],
        service=row["service"],
        outcome=row["outcome"],
        attempt_number=row["attempt_number"],
        is_canary=bool(row["is_canary"]),
        mesh_rejected=bool(row["mesh_rejected"]),
        latency_ms=row["latency_ms"],
    )
