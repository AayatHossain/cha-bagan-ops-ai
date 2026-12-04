"""Remembers the model's answers, so the same evidence is sent to the model only once.

The page polls every few seconds; without this each poll would be a paid
model call. The key is a hash of the whole request, so any change to the
evidence, the prompt or the model asks again.
"""
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelAnswer:
    model: str
    response: str
    input_tokens: int
    output_tokens: int
    seconds: float


class SqliteReasoningCache:
    def __init__(self, database_path: Path):
        self._path = Path(database_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS model_answers (
                    request_hash TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    response TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    seconds REAL NOT NULL
                )"""
            )

    def get(self, request_hash: str) -> ModelAnswer | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT model, response, input_tokens, output_tokens, seconds FROM model_answers WHERE request_hash = ?",
                (request_hash,),
            ).fetchone()
        return ModelAnswer(*row) if row else None

    def put(self, request_hash: str, answer: ModelAnswer) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO model_answers VALUES (?, ?, ?, ?, ?, ?)",
                (request_hash, answer.model, answer.response, answer.input_tokens, answer.output_tokens, answer.seconds),
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path)
