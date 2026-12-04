"""Notifications: pages and tickets, kept in SQLite. Implements the Notification port.

It listens to new history events (Observer): no stage calls it directly.
A real deployment would swap this for a pager or a ticket system.
"""
import sqlite3
from contextlib import closing
from datetime import timezone
from pathlib import Path
from typing import Sequence

from chabagan.core.incidents import history as h
from chabagan.core.incidents.history import HistoryEvent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL,
    kind        TEXT NOT NULL,  -- page, ticket, approval or escalation
    at          TEXT NOT NULL,
    message     TEXT NOT NULL
);
"""


class SqliteNotifier:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    def on_events(self, events: Sequence[HistoryEvent]) -> None:
        notices = [notice for event in events if (notice := _notice(event))]
        if not notices:
            return
        with closing(self._connect()) as connection, connection:
            connection.executemany("INSERT INTO notifications (incident_id, kind, at, message) VALUES (?, ?, ?, ?)", notices)

    def clear_for_demo(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM notifications")

    def list(self) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM notifications ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        return connection


def _notice(event: HistoryEvent) -> tuple | None:
    """Which events reach a person, and how."""
    at = event.at.astimezone(timezone.utc).isoformat()
    if event.event_type == h.INCIDENT_DETECTED and event.data.get("notify"):
        return (event.incident_id, event.data["notify"], at, event.data["title"])
    if event.event_type == h.APPROVAL_REQUESTED:
        return (event.incident_id, "approval", at, event.note)
    if event.event_type == h.INCIDENT_ESCALATED:
        return (event.incident_id, "escalation", at, event.note)
    return None
