"""SQLite history of every incident. Implements the AuditStore port.

Events are only ever inserted. Each incident's events are numbered from 1;
a write that expected another count is refused, so two people acting on the
same incident at once cannot both move it.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from chabagan.core.incidents.errors import ConcurrentChange
from chabagan.core.incidents.history import HistoryEvent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS history_events (
    incident_id   TEXT NOT NULL,
    sequence      INTEGER NOT NULL,
    entity_id     TEXT NOT NULL,
    event_type    TEXT NOT NULL,
    actor         TEXT NOT NULL,
    role          TEXT NOT NULL,
    at            TEXT NOT NULL,
    note          TEXT NOT NULL,
    status_before TEXT,
    status_after  TEXT,
    data          TEXT NOT NULL,  -- a JSON object
    PRIMARY KEY (incident_id, sequence)
);
CREATE INDEX IF NOT EXISTS idx_events_by_entity ON history_events (entity_id);
CREATE TABLE IF NOT EXISTS incident_numbers (number INTEGER PRIMARY KEY AUTOINCREMENT);
"""


class SqliteAuditStore:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    def clear_for_demo(self) -> None:
        """Remove every incident and its history. Only the demo reset calls this; the platform never does."""
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM history_events")
            connection.execute("DELETE FROM incident_numbers")
            connection.execute("DELETE FROM sqlite_sequence WHERE name = 'incident_numbers'")

    def new_incident_id(self) -> str:
        with closing(self._connect()) as connection, connection:
            number = connection.execute("INSERT INTO incident_numbers DEFAULT VALUES").lastrowid
        return f"INC-{number:03d}"

    def append(self, events: Sequence[HistoryEvent], expected_count: int) -> list[HistoryEvent]:
        if not events:
            return []
        incident_id = events[0].incident_id
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")  # one writer at a time: the count below cannot go stale
            (count,) = connection.execute(
                "SELECT COUNT(*) FROM history_events WHERE incident_id = ?", (incident_id,)
            ).fetchone()
            if count != expected_count:
                raise ConcurrentChange(incident_id)
            written = [_numbered(event, count + position) for position, event in enumerate(events, start=1)]
            connection.executemany(
                "INSERT INTO history_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [_row(event) for event in written]
            )
            connection.execute("COMMIT")
            return written
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def incident_events(self, incident_id: str) -> list[HistoryEvent]:
        return self._select("WHERE incident_id = ?", (incident_id,))

    def entity_events(self, entity_id: str) -> list[HistoryEvent]:
        return self._select("WHERE entity_id = ? OR incident_id = ?", (entity_id, entity_id))

    def all_events(self) -> list[HistoryEvent]:
        return self._select("", ())

    def _select(self, where: str, values: tuple) -> list[HistoryEvent]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"SELECT * FROM history_events {where} ORDER BY incident_id, sequence", values
            ).fetchall()
        return [_event(row) for row in rows]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection


def _numbered(event: HistoryEvent, sequence: int) -> HistoryEvent:
    return HistoryEvent(**{**event.__dict__, "sequence": sequence})


def _row(event: HistoryEvent) -> tuple:
    return (
        event.incident_id,
        event.sequence,
        event.entity_id,
        event.event_type,
        event.actor,
        event.role,
        event.at.astimezone(timezone.utc).isoformat(),
        event.note,
        event.status_before,
        event.status_after,
        json.dumps(event.data, default=str),
    )


def _event(row: sqlite3.Row) -> HistoryEvent:
    return HistoryEvent(
        incident_id=row["incident_id"],
        entity_id=row["entity_id"],
        event_type=row["event_type"],
        actor=row["actor"],
        role=row["role"],
        at=datetime.fromisoformat(row["at"]),
        note=row["note"],
        status_before=row["status_before"],
        status_after=row["status_after"],
        data=json.loads(row["data"]),
        sequence=row["sequence"],
    )
