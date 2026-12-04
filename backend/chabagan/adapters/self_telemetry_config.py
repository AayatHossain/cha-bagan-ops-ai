"""Reads the self_telemetry section of config/telemetry.yaml (statement R13) and the backend addresses it probes.

CHABAGAN_TELEMETRY_CONFIG names another file; CHABAGAN_SELF_SERVICE_NAME gives
one API instance its own name (the alert proof uses this, so its alerts are
not mixed with the demo API's). CHABAGAN_SELF_TELEMETRY=0 switches the export off.
"""
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from chabagan.core.errors import ConfigError
from chabagan.settings import shipped_config

BACKENDS = ("collector", "prometheus", "loki", "tempo")
# Each backend's readiness address, relative to its base address in the backends section.
_READY_PATHS = {"prometheus": "/-/ready", "loki": "/ready", "tempo": "/ready"}


@dataclass(frozen=True)
class OwnSlo:
    availability: float
    latency_seconds: float
    latency_target: float
    window_seconds: int


@dataclass(frozen=True)
class AlertThresholds:
    worker_stall_seconds: float
    queue_age_seconds: float
    dead_mans_switch_seconds: float


@dataclass(frozen=True)
class SelfTelemetryConfig:
    enabled: bool
    otlp_http: str
    service_name: str
    export_interval_seconds: float
    export_timeout_seconds: float
    max_queue_size: int
    probe_timeout_seconds: float
    probe_every_seconds: float
    slo: OwnSlo
    alerts: AlertThresholds
    health_urls: dict[str, str]  # backend -> the address that says it is ready
    prometheus: str
    alert_proof: dict


def config_path() -> Path:
    return Path(os.environ.get("CHABAGAN_TELEMETRY_CONFIG") or shipped_config("telemetry.yaml"))


def load_self_telemetry_config(path: Path | None = None) -> SelfTelemetryConfig:
    path = path or config_path()
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        own, backends = raw["self_telemetry"], raw["backends"]
        return SelfTelemetryConfig(
            enabled=bool(own["enabled"]) and os.environ.get("CHABAGAN_SELF_TELEMETRY", "1") != "0",
            otlp_http=own["otlp_http"].rstrip("/"),
            service_name=os.environ.get("CHABAGAN_SELF_SERVICE_NAME") or own["service_name"],
            export_interval_seconds=float(own["export_interval_seconds"]),
            export_timeout_seconds=float(own["export_timeout_seconds"]),
            max_queue_size=int(own["max_queue_size"]),
            probe_timeout_seconds=float(own["probe_timeout_seconds"]),
            probe_every_seconds=float(own["probe_every_seconds"]),
            slo=OwnSlo(**own["slo"]),
            alerts=AlertThresholds(**own["alerts"]),
            health_urls=_health_urls(backends),
            prometheus=backends["prometheus"].rstrip("/"),
            alert_proof=dict(own.get("alert_proof") or {}),
        )
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError) as problem:
        raise ConfigError(f"cannot read self_telemetry from {path}: {problem}") from problem


def _health_urls(backends: dict) -> dict[str, str]:
    urls = {"collector": backends["collector_health"].rstrip("/") + "/"}
    for name, ready in _READY_PATHS.items():
        urls[name] = backends[name].rstrip("/") + ready
    return urls
