"""When will a GitOps controller put Git's value back over a direct (out-of-band) change?

Argo CD with self-heal reverts drift as soon as it notices it, unless a deny
sync window pauses it. A Flux Kustomization reconciles on a timer and puts
Git's value back without asking ("drift corrected"), so a direct fix is
silently undone at the next reconcile.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from chabagan.core.git_remediation.sync_windows import SyncWindow, active_deny
from chabagan.core.model import ChangeRecord, SyncController

RECONCILE_EVENTS = ("reconcile", "sync")


@dataclass(frozen=True)
class RevertPrediction:
    controller: str
    by: datetime | None  # the latest moment a direct change survives; None when the controller gives no timing
    how: str
    silent: bool  # True: nobody is told when it happens (a timed reconcile)


def predict_revert(
    controller: SyncController, changes: Sequence[ChangeRecord], at: datetime, windows: Sequence[SyncWindow] = ()
) -> RevertPrediction | None:
    """None when the controller does not put Git's value back over drift."""
    if not controller.self_heal:
        return None
    held = active_deny(windows, controller.name, controller.app, at)
    if held:
        return RevertPrediction(
            controller.name, held.ends,
            f"{controller.name} is paused on {controller.path} by a deny sync window until {held.ends.isoformat()}; "
            "it puts Git's value back after that",
            False,
        )
    if controller.interval_seconds:
        interval = timedelta(seconds=controller.interval_seconds)
        return RevertPrediction(
            controller.name, _next_reconcile(controller, changes, at, interval),
            f"{controller.name} ({controller.kind}) reconciles {controller.path} every {int(interval.total_seconds() // 60)} minutes "
            "and silently puts Git's value back at the next one",
            True,
        )
    seconds = controller.revert_within_seconds
    return RevertPrediction(
        controller.name, at + timedelta(seconds=seconds) if seconds else None,
        f"{controller.name} (app {controller.app}) self-heals {controller.path}: it reverts any out-of-band change as soon as it notices it"
        + (f", within {seconds} seconds" if seconds else ""),
        False,
    )


def _next_reconcile(controller: SyncController, changes: Sequence[ChangeRecord], at: datetime, interval: timedelta) -> datetime:
    """The first reconcile after `at`: from the last one seen, or at most one interval away when none was seen."""
    seen = sorted(
        change.at for change in changes
        if change.source == "gitops" and change.details.get("controller") == controller.name
        and change.details.get("event") in RECONCILE_EVENTS and change.at <= at
    )
    if not seen:
        return at + interval
    following = seen[-1]
    while following <= at:
        following += interval
    return following
