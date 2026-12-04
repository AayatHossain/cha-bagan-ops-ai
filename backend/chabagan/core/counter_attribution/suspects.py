"""Rank every change from the four sources by mechanism, not by which is newest (statement R10).

A change is a suspect only if it sits on the failing path, can produce this
kind of failure (its field belongs to the mechanism and moved the harmful
way, and the mechanism's counter rose), and came before the failures. Every
other change is ruled out with its reason, so the list shows what was searched.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from chabagan.core.counter_attribution.catalog import (
    APPLICATION_SOURCES,
    HIGHER,
    LOWER,
    NO_HEALTHY,
    OVERFLOW,
    PARTIAL_EJECTION,
    SLOW,
    UPSTREAM_ERROR,
    mechanisms_for,
)
from chabagan.core.counter_attribution.reading import CounterReading
from chabagan.core.model import ChangeRecord

SUSPECT, RULED_OUT, UNAVAILABLE = "suspect", "ruled_out", "evidence_unavailable"
GRACE = timedelta(minutes=1)  # a change recorded within a minute of the onset still counts as before it


@dataclass(frozen=True)
class Authorship:
    """Who made a change, kept apart: the author, who merged it, and what kind of actor each is."""

    author: str | None
    author_kind: str  # human, bot, service account, controller or unknown
    merged_by: str | None
    merged_by_kind: str | None
    signed: bool | None
    squash: bool
    via: str | None  # for example "kubectl/v1.31 edit"
    emergency: bool
    change_record: str | None  # the change-record id an emergency is tied to


@dataclass(frozen=True)
class Suspect:
    change: ChangeRecord
    verdict: str  # SUSPECT, RULED_OUT or UNAVAILABLE
    reasons: tuple[str, ...]
    counters: tuple[str, ...] = ()  # the mechanism counters that back it
    authorship: Authorship | None = None
    distance: timedelta = field(default=timedelta(0))  # how long before the onset it was made


def rank(changes, mode: str, upstream: str | None, caller: str | None, onset: datetime,
         readings: dict[str, CounterReading], emergency_pattern: str, failed: float = 0) -> list[Suspect]:
    """Suspects first. Among them: made before the failures, then the one whose counter counts the failures most
    closely (the direct mechanism, not a precursor), then the earliest (a later change cannot have started the
    failures). Never simply the newest."""
    judged = [_judge(change, mode, upstream, caller, onset, readings, emergency_pattern, changes) for change in changes]
    order = {SUSPECT: 0, UNAVAILABLE: 1, RULED_OUT: 2}
    return sorted(judged, key=lambda item: (order[item.verdict], item.distance < timedelta(0), _fit(item, readings, failed), item.change.at))


def _fit(item: "Suspect", readings, failed: float) -> float:
    """How far the mechanism counter is from the number of failed requests: 0 is an exact count."""
    counts = [reading.during for reading in readings.values() if set(reading.series_ids) & set(item.counters)]
    return min((abs(count - failed) / failed for count in counts), default=1.0) if failed else 0.0


def _judge(change: ChangeRecord, mode: str, upstream, caller, onset, readings, emergency_pattern, changes) -> Suspect:
    authorship = _authorship(change, emergency_pattern)
    distance = onset - change.at
    if change.details.get("verb") == "get":
        return Suspect(change, RULED_OUT, ("a read, not a change",), authorship=authorship, distance=distance)
    if not _on_path(change, upstream, caller):
        return Suspect(change, RULED_OUT, (f"{change.target} is not on the failing path ({caller} calling {upstream})",),
                       authorship=authorship, distance=distance)
    if change.at > onset + GRACE:
        return Suspect(change, RULED_OUT, (f"made {_minutes(-distance)} minutes after the failures began",),
                       authorship=authorship, distance=distance)
    verdict, reasons, counters = _mechanism(change, mode, readings, changes)
    return Suspect(change, verdict, reasons, counters, authorship, distance)


def _mechanism(change: ChangeRecord, mode: str, readings, changes) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    application = change.source in APPLICATION_SOURCES and not (change.field or "").startswith("trafficPolicy")
    if mode in (UPSTREAM_ERROR, SLOW):
        if application:
            return SUSPECT, (f"it changes how {change.target} behaves, and the upstream itself answered with errors",), ()
        return RULED_OUT, ("a mesh limit refuses calls with a proxy flag (UO or UH); these failures came from the upstream itself",), ()
    if application:
        return RULED_OUT, (f"an application change would show errors reported by the upstream too; here the proxy refused the calls ({mode})",), ()
    matches = [mechanism for mechanism in mechanisms_for(mode) if mechanism.field in (change.field or "")]
    if not matches:
        return RULED_OUT, (f"{change.field or 'this change'} cannot produce {mode.replace('_', ' ')}",), ()
    mechanism = matches[0]
    if not _moved_harmfully(change, mechanism.harmful, changes):
        return RULED_OUT, (f"{change.field} moved {change.previous} -> {change.current}, the safe way",), ()
    reading = readings.get(mechanism.counter)
    if reading is None or not reading.collected:
        return UNAVAILABLE, (f"{mechanism.counter} is not exported by this proxy (proxyStatsMatcher): the evidence that would confirm "
                             f"{change.field} is unavailable",), ()
    if not reading.rising:
        return RULED_OUT, (f"{mechanism.counter} stayed flat: {change.field} did not bind",), ()
    return SUSPECT, (f"{change.field} {change.previous} -> {change.current}, and {mechanism.counter} rose",), reading.series_ids


def _on_path(change: ChangeRecord, upstream: str | None, caller: str | None) -> bool:
    """The change names the caller or the upstream: by full name, by base name ("ledger" in
    payments-to-ledger or ledger.strict-idempotency), or in the image it deploys."""
    text = f"{change.target or ''} {change.current or ''}".lower()
    names = [name for name in (upstream, caller) if name]
    bases = [name.lower().removesuffix("-service").removesuffix("-api") for name in names]
    return any(name.lower() in text for name in names) or any(re.search(rf"\b{re.escape(base)}\b", text) for base in bases)


def _moved_harmfully(change: ChangeRecord, harmful: str, changes) -> bool:
    previous = change.previous if change.previous is not None else _earlier_value(change, changes)
    try:
        before, after = float(previous), float(change.current)
    except (TypeError, ValueError):
        return True  # not a number: the direction cannot be judged, so it is not ruled out on it
    return after < before if harmful == LOWER else after > before


def _earlier_value(change: ChangeRecord, changes) -> str | None:
    """The value an earlier change left on the same field, for a record that does not say what it replaced."""
    earlier = [item for item in changes if item.target == change.target and item.field == change.field and item.at < change.at and item.current]
    return max(earlier, key=lambda item: item.at).current if earlier else None


def _authorship(change: ChangeRecord, emergency_pattern: str) -> Authorship:
    details = change.details
    merged_by = details.get("merged_by")
    record = details.get("change_record")
    emergency = bool(details.get("is_emergency")) or bool(re.search(emergency_pattern, change.message or ""))
    return Authorship(
        author=change.actor,
        author_kind=_kind(change.actor, change.source),
        merged_by=merged_by,
        merged_by_kind=_kind(merged_by, change.source) if merged_by else None,
        signed=details.get("signed"),
        squash=bool(details.get("squash")),
        via=details.get("user_agent"),
        emergency=emergency,
        change_record=record,
    )


def _kind(actor: str | None, source: str) -> str:
    text = (actor or "").lower()
    if not text or text.startswith("unknown"):
        return "unknown"
    if text.startswith("system:serviceaccount:"):
        return "service account"
    if "[bot]" in text or re.search(r"(^|[-.])bot(@|$)", text) or text.endswith("-bot"):
        return "bot"
    if source == "gitops" or text in ("auto-sync", "self-heal", "argocd", "flux"):
        return "controller"
    return "human"


def _minutes(length: timedelta) -> int:
    return int(length.total_seconds() // 60)
