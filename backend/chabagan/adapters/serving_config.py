"""Reads config/serving.yaml: the limits GET /api/ready judges the dependencies by."""
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import yaml

from chabagan.core.errors import ConfigError
from chabagan.core.serving.readiness import ReadinessLimits


@dataclass(frozen=True)
class ServingConfig:
    limits: ReadinessLimits
    database_timeout_seconds: float


def load_serving_config(path: Path) -> ServingConfig:
    try:
        readiness = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["readiness"]
        return ServingConfig(
            limits=ReadinessLimits(
                worker_heartbeat_max_age=timedelta(seconds=float(readiness["worker_heartbeat_max_age_seconds"])),
                oldest_waiting_max_age=timedelta(seconds=float(readiness["oldest_waiting_action_max_age_seconds"])),
            ),
            database_timeout_seconds=float(readiness["database_timeout_seconds"]),
        )
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError) as problem:
        raise ConfigError(f"cannot read the serving settings in {path}: {problem}") from problem
