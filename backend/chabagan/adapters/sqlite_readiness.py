"""Checks that the shared SQLite database can be read and written, for GET /api/ready (statement R17)."""
import sqlite3
from contextlib import closing
from pathlib import Path


def probe_database(path: Path, timeout_seconds: float) -> str | None:
    """None when the database answered a read and accepted a write, otherwise what went wrong.

    The write is rolled back, so the probe changes nothing. mode=rw never
    creates a missing file: a deleted database is reported, not replaced.
    """
    try:
        with closing(sqlite3.connect(f"file:{Path(path).as_posix()}?mode=rw", uri=True, isolation_level=None, timeout=timeout_seconds)) as connection:
            connection.execute("SELECT COUNT(*) FROM outbox").fetchone()
            connection.execute("BEGIN IMMEDIATE")  # waits at most timeout_seconds for another writer
            try:
                connection.execute("CREATE TABLE readiness_write_probe (id INTEGER)")
            finally:
                connection.execute("ROLLBACK")
        return None
    except sqlite3.Error as problem:
        return f"{type(problem).__name__}: {problem}"
