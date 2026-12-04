"""GitOps sync windows (Argo CD): while a deny window is active the controller neither syncs nor self-heals.

Schedules are read in their own time zone. A daily "minute hour * * *" schedule
is supported, which is what the fixtures declare; anything else is reported as
not understood rather than guessed.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

DENY, ALLOW = "deny", "allow"


@dataclass(frozen=True)
class SyncWindow:
    controller: str
    kind: str  # DENY or ALLOW
    minute: int
    hour: int
    duration: timedelta
    applications: tuple[str, ...]
    manual_sync: bool  # whether a person may still sync by hand during the window
    timezone: str


@dataclass(frozen=True)
class ActiveWindow:
    window: SyncWindow
    starts: datetime
    ends: datetime


def parse_windows(raw: Sequence[dict]) -> list[SyncWindow]:
    windows = []
    for item in raw or ():
        minute, hour, *rest = item["schedule"].split()
        if rest != ["*", "*", "*"] or not (minute.isdigit() and hour.isdigit()):
            raise ValueError(f"sync window schedule '{item['schedule']}' is not a daily 'minute hour * * *' schedule")
        windows.append(SyncWindow(
            controller=item.get("controller", ""),
            kind=item.get("kind", DENY),
            minute=int(minute),
            hour=int(hour),
            duration=_duration(item["duration"]),
            applications=tuple(item.get("applications") or ("*",)),
            manual_sync=bool(item.get("manual_sync", False)),
            timezone=item.get("timezone", "UTC"),
        ))
    return windows


def active_deny(windows: Sequence[SyncWindow], controller: str, app: str, at: datetime) -> ActiveWindow | None:
    """The deny window that holds this controller's application at this moment, if any."""
    for window in windows:
        if window.kind != DENY or (window.controller and window.controller != controller):
            continue
        if "*" not in window.applications and app not in window.applications:
            continue
        zone = ZoneInfo(window.timezone)
        local = at.astimezone(zone)
        for day in (local.date() - timedelta(days=1), local.date()):
            starts = datetime(day.year, day.month, day.day, window.hour, window.minute, tzinfo=zone)
            if starts <= local < starts + window.duration:
                return ActiveWindow(window, starts, starts + window.duration)
    return None


def _duration(text: str) -> timedelta:
    units = {"m": "minutes", "h": "hours", "d": "days"}
    return timedelta(**{units[text[-1]]: int(text[:-1])})
