"""The live readings behind the dashboard and the 14B alerts (statement R13, 14B).

Reads the platform's own store: the services it watches (through the same
evaluators as the Observe stage), the worker's heartbeat, the action queue,
the actions run, and the values a self-healing controller put back. It also
checks whether the telemetry backends and the model answer, and reads the
alerts' state from Prometheus. Each reading is cached for a few seconds, so
the dashboard and every metrics collection share one computation.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx

from chabagan.adapters.controller_standin import ControllerStandIn
from chabagan.adapters.self_telemetry_config import BACKENDS, SelfTelemetryConfig
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.counter_slo.observe import observe_counters
from chabagan.core.observe import observe
from chabagan.core.remediation.commands import PRECONDITION_FAILED
from chabagan.core.self_watch.live import ServiceReading, Watched, counter_readings, request_reading, watched_services
from chabagan.core.self_watch.reverts import Revert, current_reverts, reverts_seen

ALERT_GROUP_PREFIX = "cha-bagan-ops"  # the rule groups of stack/rules/platform.yml


@dataclass(frozen=True)
class Probe:
    name: str
    up: bool
    detail: str
    checked_at: float


class TtlCache:
    """One value per key, recomputed when older than its time to live."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self._seconds, self._clock = seconds, clock
        self._values: dict = {}
        self._lock = threading.Lock()

    def get(self, key, compute: Callable[[], object]):
        with self._lock:
            found = self._values.get(key)
            if found and self._clock() - found[0] < self._seconds:
                return found[1]
        value = compute()
        with self._lock:
            self._values[key] = (self._clock(), value)
        return value


class PlatformWatch:
    def __init__(self, platform, slo_config_path: Path, config: SelfTelemetryConfig, standin: ControllerStandIn,
                 model_state: Callable[[], dict], client: httpx.Client | None = None, now: Callable[[], datetime] | None = None):
        self._platform = platform
        self._slo_path = Path(slo_config_path)
        self.config = config
        self.standin = standin
        self._model_state = model_state
        self._client = client or httpx.Client(timeout=config.probe_timeout_seconds)
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._started = self._now()
        self._short = TtlCache(2.0)  # store readings shared by the dashboard and every collection
        self._readings = TtlCache(60.0)  # one dataset's evaluation; recomputed when the SLO file changes
        self._probes = TtlCache(config.probe_every_seconds)

    # ---- the watched services (the dashboard's table, alert 1) ----

    def readings(self) -> list[ServiceReading]:
        return self._short.get("readings", lambda: [
            reading for watched in watched_services(self._incidents()) for reading in self._read(watched)
        ])

    def _read(self, watched: Watched) -> list[ServiceReading]:
        version = self._slo_path.stat().st_mtime_ns
        return self._readings.get((watched, version), lambda: self._evaluate(watched))

    def _evaluate(self, watched: Watched) -> list[ServiceReading]:
        """The same evaluators the Observe stage uses: R1 for request rows, R8 for counters."""
        store, config = self._platform.store, load_slo_config(self._slo_path)
        dataset = store.get_dataset(watched.dataset_id)
        if dataset is None:
            return []
        if store.request_counts(dataset.id):
            report = observe(dataset, config, store)
            return [request_reading(watched, item) for item in report.services if item.slo.service == watched.service and item.has_data]
        report = observe_counters(dataset, config, store)
        return counter_readings(watched, dataset, report.results, store.counter_series(dataset.id), config) if report else []

    # ---- the worker and the queue (alert 2) ----

    def worker_and_queue(self) -> dict:
        return self._short.get("queue", self._queue_reading)

    def _queue_reading(self) -> dict:
        state, now, alerts = self._platform.audit.queue_state(), self._now(), self.config.alerts
        # No heartbeat ever: the worker has not run since this instance started, so its age counts from then.
        last_seen = _parse(state["worker_last_seen"]) or self._started
        heartbeat_age = max(0.0, (now - last_seen).total_seconds())
        oldest = _parse(state["oldest_waiting_since"])
        oldest_age = max(0.0, (now - oldest).total_seconds()) if oldest else 0.0
        return {
            "worker": {
                "last_seen": state["worker_last_seen"],
                "heartbeat_age_seconds": heartbeat_age,
                "stall_threshold_seconds": alerts.worker_stall_seconds,
                "healthy": heartbeat_age <= alerts.worker_stall_seconds,
            },
            "queue": {
                "depth": state["waiting"],
                "oldest_waiting_since": state["oldest_waiting_since"],
                "oldest_age_seconds": oldest_age,
                "age_threshold_seconds": alerts.queue_age_seconds,
                "too_old": oldest_age > alerts.queue_age_seconds,
            },
        }

    def actions(self) -> dict:
        """Every action the worker ran, by outcome. A failed precondition is the one failure."""
        def count() -> dict:
            outcomes: dict[str, int] = {}
            for incident in self._incidents():
                for execution in incident.executions:
                    outcomes[execution["outcome"]] = outcomes.get(execution["outcome"], 0) + 1
            failed = outcomes.get(PRECONDITION_FAILED, 0)
            return {"by_outcome": outcomes, "succeeded": sum(outcomes.values()) - failed, "failed": failed}
        return self._short.get("actions", count)

    # ---- values a controller put back (alert 3) ----

    def reverts(self) -> tuple[list[Revert], int]:
        def read():
            incidents, writes = self._incidents(), self.standin.writes()
            return current_reverts(incidents, writes), reverts_seen(incidents, writes)
        return self._short.get("reverts", read)

    # ---- backends, the model, the alerts ----

    def probes(self) -> list[Probe]:
        return self._probes.get("probes", self._probe_all)

    def _probe_all(self) -> list[Probe]:
        with ThreadPoolExecutor(max_workers=len(BACKENDS)) as pool:
            return list(pool.map(self._probe, BACKENDS))

    def _probe(self, name: str) -> Probe:
        url = self.config.health_urls[name]
        try:
            response = self._client.get(url)
            up = response.status_code < 400
            return Probe(name, up, f"{url} answered {response.status_code}", time.time())
        except httpx.HTTPError as problem:
            return Probe(name, False, f"{url} did not answer ({type(problem).__name__})", time.time())

    def model(self) -> dict:
        return self._model_state()

    def alerts(self) -> dict:
        return self._probes.get("alerts", self._read_alerts)

    def _read_alerts(self) -> dict:
        """The alerting rules of stack/rules/platform.yml and their state, as Prometheus evaluates them."""
        url = f"{self.config.prometheus}/api/v1/rules?type=alert"
        try:
            groups = self._client.get(url).json()["data"]["groups"]
        except (httpx.HTTPError, ValueError, KeyError) as problem:
            return {"reachable": False, "source": url, "detail": f"Prometheus did not answer ({type(problem).__name__})", "rules": []}
        rules = [
            _rule(rule, self.config.service_name)
            for group in groups if group["name"].startswith(ALERT_GROUP_PREFIX)
            for rule in group["rules"]
        ]
        return {"reachable": True, "source": url, "detail": "", "rules": rules}

    def _incidents(self):
        return self._short.get("incidents", self._platform.incidents.incidents)


def _rule(rule: dict, platform_name: str) -> dict:
    """One alert rule with only this platform's active alerts (a rule with no platform label, the Watchdog, is shared)."""
    mine = [alert for alert in rule.get("alerts", []) if alert["labels"].get("platform", platform_name) == platform_name]
    firing = [alert for alert in mine if alert["state"] == "firing"]
    return {
        "name": rule["name"],
        "state": "firing" if firing else ("pending" if mine else "inactive"),
        "condition": rule.get("annotations", {}).get("condition", ""),
        "window": rule.get("annotations", {}).get("window", ""),
        "recovery": rule.get("annotations", {}).get("recovery", ""),
        "for_seconds": rule.get("duration", 0),
        "active": [{"labels": alert["labels"], "state": alert["state"], "active_at": alert.get("activeAt"),
                    "summary": alert.get("annotations", {}).get("summary", "")} for alert in mine],
    }


def _parse(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None
