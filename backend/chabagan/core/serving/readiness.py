"""Is this API instance ready for traffic? Judged from the state of what it depends on (statement R17).

Liveness only says the process answers. Readiness looks at the dependencies:
the shared database, the worker that applies queued actions, the age of the
action queue and the model. Each check says ok, degraded or failing, and why.
A failing check makes the instance not ready. A degraded one does not: when
the model's circuit breaker is open the rules read the evidence instead.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

OK = "ok"
DEGRADED = "degraded"
FAILING = "failing"

READY = "ready"
NOT_READY = "not_ready"


@dataclass(frozen=True)
class ReadinessLimits:
    """From config/serving.yaml."""

    worker_heartbeat_max_age: timedelta  # the worker writes a heartbeat on every poll
    oldest_waiting_max_age: timedelta  # an action waiting longer than this means the queue is stuck


@dataclass(frozen=True)
class DependencyState:
    """What the adapters observed just now."""

    database_problem: str | None  # None: the database could be read and written
    waiting_actions: int = 0
    oldest_waiting_since: datetime | None = None
    worker_last_seen: datetime | None = None
    inline_worker: bool = False  # True: this instance runs the worker inside itself
    model_breaker_refusal: str | None = None  # None: the model's circuit breaker is closed


@dataclass(frozen=True)
class Check:
    name: str
    state: str  # ok, degraded or failing
    detail: str


@dataclass(frozen=True)
class Readiness:
    status: str  # ready, degraded or not_ready
    checks: tuple[Check, ...]

    @property
    def ready(self) -> bool:
        return self.status != NOT_READY

    def problems(self) -> list[str]:
        """One line per check that is not ok, naming what is wrong."""
        return [f"{check.name}: {check.detail}" for check in self.checks if check.state != OK]


def assess_readiness(state: DependencyState, limits: ReadinessLimits, now: datetime) -> Readiness:
    checks = (
        _database_check(state),
        _worker_check(state, limits, now),
        _queue_check(state, limits, now),
        _model_check(state),
    )
    return Readiness(_overall(checks), checks)


def _overall(checks: tuple[Check, ...]) -> str:
    states = {check.state for check in checks}
    if FAILING in states:
        return NOT_READY
    return DEGRADED if DEGRADED in states else READY


def _database_check(state: DependencyState) -> Check:
    if state.database_problem:
        return Check("database", FAILING, f"the shared database cannot be read and written: {state.database_problem}")
    return Check("database", OK, "read and written")


def _worker_check(state: DependencyState, limits: ReadinessLimits, now: datetime) -> Check:
    where = "inside this instance" if state.inline_worker else "as its own process"
    if state.database_problem:
        return Check("worker", FAILING, "unknown: its heartbeat is in the database, which cannot be read")
    if state.worker_last_seen is None:
        return Check("worker", FAILING, f"no worker has ever written a heartbeat (expected to run {where})")
    age = now - state.worker_last_seen
    if age > limits.worker_heartbeat_max_age:
        return Check("worker", FAILING, f"last heartbeat {_seconds(age)} ago, over the {_seconds(limits.worker_heartbeat_max_age)} limit; "
                                        f"queued actions are not being applied (expected to run {where})")
    return Check("worker", OK, f"heartbeat {_seconds(age)} ago, running {where}")


def _queue_check(state: DependencyState, limits: ReadinessLimits, now: datetime) -> Check:
    if state.database_problem:
        return Check("action_queue", FAILING, "unknown: the queue is in the database, which cannot be read")
    if state.oldest_waiting_since is None:
        return Check("action_queue", OK, "no action waiting")
    age = now - state.oldest_waiting_since
    if age > limits.oldest_waiting_max_age:
        return Check("action_queue", FAILING, f"{state.waiting_actions} action(s) waiting, the oldest for {_seconds(age)}, "
                                              f"over the {_seconds(limits.oldest_waiting_max_age)} limit")
    return Check("action_queue", OK, f"{state.waiting_actions} action(s) waiting, the oldest for {_seconds(age)}")


def _model_check(state: DependencyState) -> Check:
    if state.model_breaker_refusal:
        return Check("model", DEGRADED, f"{state.model_breaker_refusal}; findings wait for a reviewer")
    return Check("model", OK, "the circuit breaker is closed")


def _seconds(duration: timedelta) -> str:
    return f"{max(duration.total_seconds(), 0):.0f}s"
