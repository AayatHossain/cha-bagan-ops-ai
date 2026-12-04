"""The outbox: a request to act, saved in the same transaction as the incident's status change.

A separate worker picks entries up and applies them. Nothing is lost if the
API stops after the request, and an entry is claimed by one worker only, so
nothing runs twice.
"""
from dataclasses import dataclass
from datetime import datetime

PENDING, RUNNING, DONE = "pending", "running", "done"


@dataclass(frozen=True)
class OutboxEntry:
    key: str  # the caller's idempotency key
    incident_id: str
    action_id: str
    payload: dict  # everything the worker needs: the dataset, the action and who asked
    status: str = PENDING
    result: dict | None = None
    created_at: datetime | None = None
    claimed_at: datetime | None = None
