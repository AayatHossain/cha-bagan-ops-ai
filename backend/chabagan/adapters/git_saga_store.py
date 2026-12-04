"""SQLite store for Git remediation Sagas. Implements the SagaStore port: a Saga survives a restart and resumes."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS git_fix_runs (
    number     INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id TEXT NOT NULL DEFAULT '',
    state      TEXT NOT NULL DEFAULT '{}'   -- the Saga's steps, status and context, as JSON
);
"""


class SqliteGitSagaStore:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    def new_id(self) -> str:
        with closing(self._connect()) as connection, connection:
            number = connection.execute("INSERT INTO git_fix_runs DEFAULT VALUES").lastrowid
        return f"GITFIX-{number:04d}"

    def save(self, dataset_id: str, state: dict) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("UPDATE git_fix_runs SET dataset_id = ?, state = ? WHERE number = ?",
                               (dataset_id, json.dumps(state, default=str), _number(state["id"])))

    def load(self, saga_id: str) -> tuple[str, dict] | None:
        number = _number(saga_id)
        if number is None:
            return None
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT dataset_id, state FROM git_fix_runs WHERE number = ?", (number,)).fetchone()
        return (row[0], json.loads(row[1])) if row and row[1] != "{}" else None

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=10)


def _number(saga_id: str) -> int | None:
    prefix, _, digits = (saga_id or "").partition("-")
    return int(digits) if prefix == "GITFIX" and digits.isdigit() else None
