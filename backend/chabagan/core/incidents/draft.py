"""New history events for one incident, checked and then written together."""
from datetime import datetime

from chabagan.core.incidents.history import HistoryEvent
from chabagan.core.incidents.lifecycle import Status, check_move
from chabagan.core.roles import Account


class Draft:
    """Collects the events one command produces. Every status move is checked against the lifecycle."""

    def __init__(self, incident_id: str, status: Status | None, at: datetime, existing_events: int):
        self.incident_id = incident_id
        self.status = status
        self.at = at
        self.existing_events = existing_events  # how many events the command read; the store checks it
        self.events: list[HistoryEvent] = []

    def add(
        self,
        event_type: str,
        account: Account,
        note: str,
        *,
        move_to: Status | None = None,
        entity_id: str | None = None,
        data: dict | None = None,
    ) -> None:
        before = None
        if move_to is not None:
            if self.status is not None:
                check_move(self.status, move_to)
            before, self.status = self.status, move_to
        self.events.append(
            HistoryEvent(
                incident_id=self.incident_id,
                entity_id=entity_id or self.incident_id,
                event_type=event_type,
                actor=account.id,
                role=account.role,
                at=self.at,
                note=note,
                status_before=before.value if before else None,
                status_after=move_to.value if move_to else None,
                data=data or {},
            )
        )
