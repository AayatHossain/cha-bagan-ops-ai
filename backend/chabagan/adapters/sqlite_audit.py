"""SQLite history of every incident and the action outbox. Implements the AuditStore and Outbox ports.

Events are only ever inserted. Each incident's events are numbered from 1;
a write that expected another count is refused, so two people acting on the
same incident at once cannot both move it.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

from chabagan.core.incidents.errors import ConcurrentChange
from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.remediation.outbox import RUNNING, OutboxEntry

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
CREATE TABLE IF NOT EXISTS outbox (
    key         TEXT PRIMARY KEY,   -- the idempotency key: a second request with it is a replay
    incident_id TEXT NOT NULL,
    action_id   TEXT NOT NULL,
    payload     TEXT NOT NULL,      -- a JSON object
    status      TEXT NOT NULL,      -- pending, running or done
    result      TEXT,               -- a JSON object once done
    created_at  TEXT NOT NULL,
    claimed_at  TEXT
);
CREATE TABLE IF NOT EXISTS worker_heartbeat (id INTEGER PRIMARY KEY CHECK (id = 1), at TEXT NOT NULL);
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
            connection.execute("DELETE FROM outbox")
            connection.execute("DELETE FROM incident_numbers")
            connection.execute("DELETE FROM sqlite_sequence WHERE name = 'incident_numbers'")

    def new_incident_id(self) -> str:
        with closing(self._connect()) as connection, connection:
            number = connection.execute("INSERT INTO incident_numbers DEFAULT VALUES").lastrowid
        return f"INC-{number:03d}"

    def append(
        self, events: Sequence[HistoryEvent], expected_count: int, outbox: Sequence[OutboxEntry] = ()
    ) -> list[HistoryEvent]:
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
            connection.executemany(
                "INSERT INTO outbox VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [_outbox_row(entry) for entry in outbox]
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

    # ---- The outbox (the Outbox port) ----

    def find(self, key: str) -> OutboxEntry | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM outbox WHERE key = ?", (key,)).fetchone()
        return _outbox_entry(row) if row else None

    def claim_next(self, now: datetime, stale_after_seconds: float) -> OutboxEntry | None:
        stale_before = (now - timedelta(seconds=stale_after_seconds)).astimezone(timezone.utc).isoformat()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")  # two workers cannot claim the same entry
            row = connection.execute(
                """
                SELECT * FROM outbox
                WHERE status = 'pending' OR (status = 'running' AND claimed_at < ?)
                ORDER BY created_at LIMIT 1
                """,
                (stale_before,),
            ).fetchone()
            if row is None:
                connection.execute("COMMIT")
                return None
            claimed_at = now.astimezone(timezone.utc).isoformat()
            connection.execute("UPDATE outbox SET status = 'running', claimed_at = ? WHERE key = ?", (claimed_at, row["key"]))
            connection.execute("COMMIT")
            return OutboxEntry(**{**_outbox_entry(row).__dict__, "status": RUNNING, "claimed_at": now})
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def finish(self, key: str, result: dict) -> None:
        with closing(self._connect()) as connection:
            connection.execute("UPDATE outbox SET status = 'done', result = ? WHERE key = ?", (json.dumps(result, default=str), key))

    def heartbeat(self, now: datetime) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO worker_heartbeat (id, at) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET at = excluded.at",
                (now.astimezone(timezone.utc).isoformat(),),
            )

    def queue_state(self) -> dict:
        """For the health endpoint: entries waiting, the oldest one's age, and the worker's last sign of life."""
        with closing(self._connect()) as connection:
            waiting = connection.execute(
                "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM outbox WHERE status != 'done'"
            ).fetchone()
            beat = connection.execute("SELECT at FROM worker_heartbeat WHERE id = 1").fetchone()
        return {"waiting": waiting["n"], "oldest_waiting_since": waiting["oldest"], "worker_last_seen": beat["at"] if beat else None}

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


def _outbox_row(entry: OutboxEntry) -> tuple:
    created = (entry.created_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    result = json.dumps(entry.result, default=str) if entry.result is not None else None
    return (entry.key, entry.incident_id, entry.action_id, json.dumps(entry.payload, default=str), entry.status, result, created, None)


def _outbox_entry(row: sqlite3.Row) -> OutboxEntry:
    return OutboxEntry(
        key=row["key"],
        incident_id=row["incident_id"],
        action_id=row["action_id"],
        payload=json.loads(row["payload"]),
        status=row["status"],
        result=json.loads(row["result"]) if row["result"] else None,
        created_at=datetime.fromisoformat(row["created_at"]),
        claimed_at=datetime.fromisoformat(row["claimed_at"]) if row["claimed_at"] else None,
    )
