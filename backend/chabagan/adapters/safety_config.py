"""Reads config/safety.yaml: the hold time, the emergency pattern and who counts as a human."""
from pathlib import Path

import yaml

from chabagan.adapters.yaml_config import parse_duration
from chabagan.core.errors import ConfigError
from chabagan.core.planning.safety_config import SafetyConfig


def load_safety_config(path: Path) -> SafetyConfig:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        return SafetyConfig(
            human_change_hold=parse_duration(raw["human_change_hold"]),
            emergency_pattern=str(raw["emergency_pattern"]),
            machine_principal_pattern=str(raw["machine_principal_pattern"]),
            idempotent_routes=tuple(str(item) for item in raw.get("idempotent_routes", [])),
            recovered_below_burn_rate=float(raw.get("recovered_below_burn_rate", 1.0)),
            max_failed_verifications=int(raw.get("max_failed_verifications", 2)),
            symptom_window=parse_duration(raw.get("symptom_window", "5m")),
            symptom_hold=parse_duration(raw.get("symptom_hold", "10m")),
        )
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError) as problem:
        raise ConfigError(f"cannot read the safety rules in {path}: {problem}") from problem
