"""SQLite storage for logs, trace spans and change history.

Implements the LogQuery, TraceQuery and ChangeEvent ports. It shares the
database file with the request store; timestamps are ISO 8601 text in UTC.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from chabagan.core.model import CanaryRoute, ChangeRecord, ConfigRevision, DatasetContents, LogLine, RemediationAttempt, SyncController, TraceSpan

_SCHEMA = """
CREATE TABLE IF NOT EXISTS log_lines (
    dataset_id       TEXT NOT NULL,
    id               TEXT NOT NULL,
    timestamp        TEXT NOT NULL,
    service          TEXT NOT NULL,
    level            TEXT NOT NULL,
    message          TEXT NOT NULL,  -- exactly as emitted
    trace_id         TEXT,
    response_flags   TEXT,
    upstream_cluster TEXT,
    request_id       TEXT,
    reporter         TEXT,
    PRIMARY KEY (dataset_id, id)
);
CREATE TABLE IF NOT EXISTS trace_spans (
    dataset_id     TEXT NOT NULL,
    id             TEXT NOT NULL,
    trace_id       TEXT NOT NULL,
    span_id        TEXT NOT NULL,
    parent_span_id TEXT,
    service        TEXT NOT NULL,
    span_kind      TEXT NOT NULL,
    status_code    TEXT NOT NULL,
    attributes     TEXT NOT NULL,  -- a JSON object
    PRIMARY KEY (dataset_id, id)
);
CREATE TABLE IF NOT EXISTS config_revisions (
    dataset_id     TEXT NOT NULL,
    id             TEXT NOT NULL,
    repository     TEXT NOT NULL,
    path           TEXT NOT NULL,
    object_kind    TEXT NOT NULL,
    object_name    TEXT NOT NULL,
    field          TEXT NOT NULL,
    previous_value TEXT NOT NULL,
    current_value  TEXT NOT NULL,
    commit_sha     TEXT NOT NULL,
    author         TEXT NOT NULL,
    committed_at   TEXT NOT NULL,
    message        TEXT NOT NULL,
    is_emergency   INTEGER NOT NULL,
    merged_at      TEXT,
    synced_at      TEXT,
    PRIMARY KEY (dataset_id, id)
);
CREATE TABLE IF NOT EXISTS remediation_attempts (
    dataset_id    TEXT NOT NULL,
    at            TEXT NOT NULL,
    action        TEXT NOT NULL,
    target        TEXT NOT NULL,
    applied_value TEXT NOT NULL,
    note          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS canary_routes (
    dataset_id     TEXT NOT NULL,
    route          TEXT NOT NULL,
    subset         TEXT NOT NULL,
    weight_percent REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_controllers (
    dataset_id            TEXT NOT NULL,
    name                  TEXT NOT NULL,
    app                   TEXT NOT NULL,
    path                  TEXT NOT NULL,
    self_heal             INTEGER NOT NULL,
    revert_within_seconds INTEGER
);
CREATE TABLE IF NOT EXISTS change_records (
    dataset_id TEXT NOT NULL,
    id         TEXT NOT NULL,
    source     TEXT NOT NULL,   -- git, gitops, k8s_audit or feature_flag
    at         TEXT NOT NULL,
    actor      TEXT,
    target     TEXT,
    field      TEXT,
    previous   TEXT,
    current    TEXT,
    message    TEXT NOT NULL,
    details    TEXT NOT NULL    -- a JSON object
);
"""
# Columns added after the first release; a database made earlier gets them on start.
_ADDED_COLUMNS = [("sync_controllers", "kind", "TEXT NOT NULL DEFAULT 'argocd'"), ("sync_controllers", "interval_seconds", "INTEGER")]

_TABLES = ("log_lines", "trace_spans", "config_revisions", "remediation_attempts", "canary_routes", "sync_controllers", "change_records")


class SqliteEvidenceStore:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)
            _add_missing_columns(connection)

    def replace_evidence(self, contents: DatasetContents) -> None:
        """Store a dataset's evidence, replacing any earlier copy."""
        dataset_id = contents.dataset.id
        with closing(self._connect()) as connection, connection:
            for table in _TABLES:
                connection.execute(f"DELETE FROM {table} WHERE dataset_id = ?", (dataset_id,))
            connection.executemany(
                "INSERT INTO log_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [_log_row(dataset_id, line) for line in contents.log_lines],
            )
            connection.executemany(
                "INSERT INTO trace_spans VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [_span_row(dataset_id, span) for span in contents.trace_spans],
            )
            connection.executemany(
                "INSERT INTO config_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [_revision_row(dataset_id, revision) for revision in contents.config_revisions],
            )
            connection.executemany(
                "INSERT INTO remediation_attempts VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (dataset_id, _to_text(attempt.at), attempt.action, attempt.target, attempt.applied_value, attempt.note)
                    for attempt in contents.remediation_attempts
                ],
            )
            connection.executemany(
                "INSERT INTO canary_routes VALUES (?, ?, ?, ?)",
                [(dataset_id, route.route, route.subset, route.weight_percent) for route in contents.canary_routes],
            )
            connection.executemany(
                "INSERT INTO sync_controllers (dataset_id, name, app, path, self_heal, revert_within_seconds, kind, interval_seconds) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (dataset_id, item.name, item.app, item.path, int(item.self_heal), item.revert_within_seconds,
                     item.kind, item.interval_seconds)
                    for item in contents.controllers
                ],
            )
            connection.executemany(
                "INSERT INTO change_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (dataset_id, item.id, item.source, _to_text(item.at), item.actor, item.target, item.field, item.previous,
                     item.current, item.message, json.dumps(dict(item.details), default=str))
                    for item in contents.change_records
                ],
            )

    def log_lines(self, dataset_id: str) -> list[LogLine]:
        return [
            LogLine(
                id=row["id"],
                timestamp=_to_time(row["timestamp"]),
                service=row["service"],
                level=row["level"],
                message=row["message"],
                trace_id=row["trace_id"],
                response_flags=row["response_flags"],
                upstream_cluster=row["upstream_cluster"],
                request_id=row["request_id"],
                reporter=row["reporter"],
            )
            for row in self._rows("log_lines", dataset_id, order_by="timestamp, id")
        ]

    def trace_spans(self, dataset_id: str) -> list[TraceSpan]:
        return [
            TraceSpan(
                id=row["id"],
                trace_id=row["trace_id"],
                span_id=row["span_id"],
                parent_span_id=row["parent_span_id"],
                service=row["service"],
                span_kind=row["span_kind"],
                status_code=row["status_code"],
                attributes=json.loads(row["attributes"]),
            )
            for row in self._rows("trace_spans", dataset_id, order_by="rowid")
        ]

    def config_revisions(self, dataset_id: str) -> list[ConfigRevision]:
        return [
            ConfigRevision(
                id=row["id"],
                repository=row["repository"],
                path=row["path"],
                object_kind=row["object_kind"],
                object_name=row["object_name"],
                field=row["field"],
                previous_value=row["previous_value"],
                current_value=row["current_value"],
                commit_sha=row["commit_sha"],
                author=row["author"],
                committed_at=_to_time(row["committed_at"]),
                message=row["message"],
                is_emergency=bool(row["is_emergency"]),
                merged_at=_to_time(row["merged_at"]),
                synced_at=_to_time(row["synced_at"]),
            )
            for row in self._rows("config_revisions", dataset_id, order_by="committed_at, rowid")
        ]

    def remediation_attempts(self, dataset_id: str) -> list[RemediationAttempt]:
        return [
            RemediationAttempt(
                at=_to_time(row["at"]),
                action=row["action"],
                target=row["target"],
                applied_value=row["applied_value"],
                note=row["note"],
            )
            for row in self._rows("remediation_attempts", dataset_id, order_by="at")
        ]

    def canary_routes(self, dataset_id: str) -> list[CanaryRoute]:
        return [
            CanaryRoute(route=row["route"], subset=row["subset"], weight_percent=row["weight_percent"])
            for row in self._rows("canary_routes", dataset_id, order_by="rowid")
        ]

    def controllers(self, dataset_id: str) -> list[SyncController]:
        return [
            SyncController(
                name=row["name"],
                app=row["app"],
                path=row["path"],
                self_heal=bool(row["self_heal"]),
                revert_within_seconds=row["revert_within_seconds"],
                kind=row["kind"],
                interval_seconds=row["interval_seconds"],
            )
            for row in self._rows("sync_controllers", dataset_id, order_by="rowid")
        ]

    def change_records(self, dataset_id: str) -> list[ChangeRecord]:
        """Changes from all four sources: git, gitops, the Kubernetes audit log and feature flags."""
        return [
            ChangeRecord(
                id=row["id"], source=row["source"], at=_to_time(row["at"]), actor=row["actor"], target=row["target"],
                field=row["field"], previous=row["previous"], current=row["current"], message=row["message"],
                details=json.loads(row["details"]),
            )
            for row in self._rows("change_records", dataset_id, order_by="at, rowid")
        ]

    def _rows(self, table: str, dataset_id: str, order_by: str) -> list[sqlite3.Row]:
        with closing(self._connect()) as connection:
            return connection.execute(
                f"SELECT * FROM {table} WHERE dataset_id = ? ORDER BY {order_by}", (dataset_id,)
            ).fetchall()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        return connection


def _add_missing_columns(connection: sqlite3.Connection) -> None:
    for table, column, definition in _ADDED_COLUMNS:
        present = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if column not in present:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _log_row(dataset_id: str, line: LogLine) -> tuple:
    return (
        dataset_id,
        line.id,
        _to_text(line.timestamp),
        line.service,
        line.level,
        line.message,
        line.trace_id,
        line.response_flags,
        line.upstream_cluster,
        line.request_id,
        line.reporter,
    )


def _span_row(dataset_id: str, span: TraceSpan) -> tuple:
    return (
        dataset_id,
        span.id,
        span.trace_id,
        span.span_id,
        span.parent_span_id,
        span.service,
        span.span_kind,
        span.status_code,
        json.dumps(dict(span.attributes)),
    )


def _revision_row(dataset_id: str, revision: ConfigRevision) -> tuple:
    return (
        dataset_id,
        revision.id,
        revision.repository,
        revision.path,
        revision.object_kind,
        revision.object_name,
        revision.field,
        revision.previous_value,
        revision.current_value,
        revision.commit_sha,
        revision.author,
        _to_text(revision.committed_at),
        revision.message,
        int(revision.is_emergency),
        _to_text(revision.merged_at),
        _to_text(revision.synced_at),
    )


def _to_text(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).isoformat() if moment else None


def _to_time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None
