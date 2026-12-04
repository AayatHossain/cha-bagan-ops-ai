"""SQLite store of agent runs, their steps, and the kill switch. Implements the TrajectoryStore and Controls ports."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from chabagan.core.agent.trajectory import QUEUED, RUNNING, AgentRun, AgentStep

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    number            INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id       TEXT NOT NULL,
    policy            TEXT NOT NULL,
    status            TEXT NOT NULL,
    started_by        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    ended_at          TEXT,
    stop_reason       TEXT,
    stop_requested_by TEXT
);
CREATE TABLE IF NOT EXISTS agent_steps (
    run_id       TEXT NOT NULL,
    number       INTEGER NOT NULL,
    at           TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    reasoning    TEXT NOT NULL,
    tool         TEXT,
    arguments    TEXT NOT NULL,
    result       TEXT NOT NULL,
    guardrails   TEXT NOT NULL,
    outcome      TEXT NOT NULL,
    duration_ms  INTEGER NOT NULL,
    tokens       INTEGER NOT NULL,
    PRIMARY KEY (run_id, number)
);
CREATE TABLE IF NOT EXISTS kill_switch_log (
    number INTEGER PRIMARY KEY AUTOINCREMENT,
    is_on  INTEGER NOT NULL,
    by     TEXT NOT NULL,
    role   TEXT NOT NULL,
    reason TEXT NOT NULL,
    at     TEXT NOT NULL
);
"""


class SqliteAgentStore:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        with closing(self._connect()) as connection, connection:
            connection.executescript(_SCHEMA)

    # ---- TrajectoryStore ----

    def new_run(self, incident_id: str, policy: str, started_by: str, at: datetime) -> AgentRun:
        with closing(self._connect()) as connection, connection:
            number = connection.execute(
                "INSERT INTO agent_runs (incident_id, policy, status, started_by, created_at) VALUES (?, ?, ?, ?, ?)",
                (incident_id, policy, QUEUED, started_by, _text(at)),
            ).lastrowid
        return self.run(_run_id(number))

    def claim_queued(self) -> AgentRun | None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")  # two workers never run the same agent run
            row = connection.execute("SELECT number FROM agent_runs WHERE status = ? ORDER BY number LIMIT 1", (QUEUED,)).fetchone()
            if row:
                connection.execute("UPDATE agent_runs SET status = ? WHERE number = ?", (RUNNING, row["number"]))
            connection.execute("COMMIT")
        finally:
            connection.close()
        return self.run(_run_id(row["number"])) if row else None

    def add_step(self, step: AgentStep) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO agent_steps VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (step.run_id, step.number, _text(step.at), step.input_digest, step.reasoning, step.tool,
                 json.dumps(step.arguments, default=str), json.dumps(step.result, default=str),
                 json.dumps(step.guardrails, default=str), step.outcome, step.duration_ms, step.tokens),
            )

    def end_run(self, run_id: str, status: str, reason: str, at: datetime) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE agent_runs SET status = ?, stop_reason = ?, ended_at = ? WHERE number = ?",
                (status, reason, _text(at), _number(run_id)),
            )

    def request_stop(self, run_id: str, by: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("UPDATE agent_runs SET stop_requested_by = ? WHERE number = ?", (by, _number(run_id)))

    def run(self, run_id: str) -> AgentRun | None:
        number = _number(run_id)
        if number is None:
            return None
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM agent_runs WHERE number = ?", (number,)).fetchone()
        return _run(row) if row else None

    def runs(self, incident_id: str) -> list[AgentRun]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM agent_runs WHERE incident_id = ? ORDER BY number", (incident_id,)).fetchall()
        return [_run(row) for row in rows]

    def steps(self, run_id: str) -> list[AgentStep]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM agent_steps WHERE run_id = ? ORDER BY number", (run_id,)).fetchall()
        return [_step(row) for row in rows]

    def clear_for_demo(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM agent_runs")
            connection.execute("DELETE FROM agent_steps")
            connection.execute("DELETE FROM sqlite_sequence WHERE name = 'agent_runs'")

    # ---- Controls ----

    def kill_switch(self) -> dict:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM kill_switch_log ORDER BY number DESC LIMIT 1").fetchone()
        if row is None:
            return {"on": False, "by": None, "role": None, "at": None, "reason": None}
        return {"on": bool(row["is_on"]), "by": row["by"], "role": row["role"], "at": row["at"], "reason": row["reason"]}

    def set_kill_switch(self, on: bool, by: str, role: str, reason: str, at: datetime) -> dict:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO kill_switch_log (is_on, by, role, reason, at) VALUES (?, ?, ?, ?, ?)", (int(on), by, role, reason, _text(at))
            )
        return self.kill_switch()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection


def _run_id(number: int) -> str:
    return f"RUN-{number:04d}"


def _number(run_id: str) -> int | None:
    prefix, _, digits = (run_id or "").partition("-")
    return int(digits) if prefix == "RUN" and digits.isdigit() else None


def _text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _run(row: sqlite3.Row) -> AgentRun:
    return AgentRun(
        id=_run_id(row["number"]),
        incident_id=row["incident_id"],
        policy=row["policy"],
        status=row["status"],
        started_by=row["started_by"],
        created_at=datetime.fromisoformat(row["created_at"]),
        ended_at=datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else None,
        stop_reason=row["stop_reason"],
        stop_requested_by=row["stop_requested_by"],
    )


def _step(row: sqlite3.Row) -> AgentStep:
    return AgentStep(
        run_id=row["run_id"],
        number=row["number"],
        at=datetime.fromisoformat(row["at"]),
        input_digest=row["input_digest"],
        reasoning=row["reasoning"],
        tool=row["tool"],
        arguments=json.loads(row["arguments"]),
        result=json.loads(row["result"]),
        guardrails=json.loads(row["guardrails"]),
        outcome=row["outcome"],
        duration_ms=row["duration_ms"],
        tokens=row["tokens"],
    )
