"""Reads config/slo.yaml into the domain's SloConfig.

The file is read on every call, so an edit takes effect on the next request.
"""
import re
from datetime import timedelta
from pathlib import Path

import yaml

from chabagan.core.errors import ConfigError
from chabagan.core.exclusions import Condition, CounterMatch, ExclusionRule
from chabagan.core.slo_config import BurnTier, MetricPathConfig, ServiceSlo, SloConfig

_TOP_LEVEL_KEYS = {"services", "exclusions", "burn_rate_ladder", "missing_history", "timezone", "metric_path"}
_DURATION = re.compile(r"^(\d+)([mhd])$")
_DURATION_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_GREATER_THAN = "_gt"


def load_slo_config(path: Path) -> SloConfig:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as problem:
        raise ConfigError(f"cannot read {path}: {problem}") from problem
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must contain a mapping of settings")

    # A misspelled key would otherwise be ignored without a word.
    unknown = set(raw) - _TOP_LEVEL_KEYS
    if unknown:
        raise ConfigError(f"unknown configuration key(s): {', '.join(sorted(unknown))}")

    try:
        return SloConfig(
            services=tuple(_service(name, values) for name, values in raw["services"].items()),
            exclusions=tuple(_exclusion(item) for item in raw.get("exclusions") or []),
            burn_rate_ladder=tuple(
                sorted((_tier(item) for item in raw["burn_rate_ladder"]), key=lambda tier: tier.tier)
            ),
            missing_history=raw["missing_history"],
            display_utc_offset=raw["timezone"]["display"],
            metric_path=_metric_path(raw["metric_path"]) if raw.get("metric_path") else None,
        )
    except KeyError as missing:
        raise ConfigError(f"missing configuration value: {missing}") from missing
    except (TypeError, AttributeError) as problem:
        raise ConfigError(f"configuration has the wrong shape: {problem}") from problem


def _service(name: str, values: dict) -> ServiceSlo:
    return ServiceSlo(
        service=name,
        edge_path=_boolean(values["edge_path"], f"{name}.edge_path"),
        measured_at=values["measured_at"],
        objective=float(values["objective"]),
        window_days=_whole_number(values["window_days"], f"{name}.window_days"),
    )


def _exclusion(item: dict) -> ExclusionRule:
    return ExclusionRule(
        id=item["id"],
        enabled=_boolean(item.get("enabled", True), f"{item['id']}.enabled"),
        conditions=tuple(_condition(key, value) for key, value in item["match"].items()),
        counters=_counters(item["counters"]) if item.get("counters") else None,
    )


def _counters(values: dict) -> CounterMatch:
    """How an exclusion rule shows up in the labelled counters."""
    unknown = set(values) - {"label", "extra_attempts", "extra_successes"}
    if unknown:
        raise ConfigError(f"unknown key(s) under counters: {', '.join(sorted(unknown))}")
    labels = values.get("label") or {}
    return CounterMatch(
        labels=tuple((str(name), str(value)) for name, value in labels.items()),
        extra_attempts=values.get("extra_attempts"),
        extra_successes=values.get("extra_successes"),
    )


def _metric_path(values: dict) -> MetricPathConfig:
    return MetricPathConfig(
        requests_counter=values["requests_counter"],
        errors_counter=values["errors_counter"],
        service_label=values["service_label"],
        measured_at_label=values["measured_at_label"],
        workload_label=values["workload_label"],
    )


def _condition(key: str, value: object) -> Condition:
    """`field: value` means equals; `field_gt: value` means greater than."""
    if key.endswith(_GREATER_THAN):
        return Condition(field=key[: -len(_GREATER_THAN)], operator="gt", value=value)
    return Condition(field=key, operator="eq", value=value)


def _tier(item: dict) -> BurnTier:
    return BurnTier(
        tier=int(item["tier"]),
        long_window=parse_duration(item["long"]),
        short_window=parse_duration(item["short"]),
        factor=float(item["factor"]),
        action=str(item["action"]),
    )


def _boolean(value: object, name: str) -> bool:
    # bool("false") is True, so a quoted "false" must be refused, not converted.
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false without quotes, got {value!r}")
    return value


def _whole_number(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be a whole number, got {value!r}")
    return value


def parse_duration(text: str) -> timedelta:
    """'5m', '6h' or '3d' as a timedelta."""
    match = _DURATION.match(str(text))
    if not match:
        raise ConfigError(f"'{text}' is not a duration; use a number followed by m, h or d, for example 30m")
    return timedelta(**{_DURATION_UNITS[match.group(2)]: int(match.group(1))})
