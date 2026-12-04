"""A mistake in config/slo.yaml must be refused with a clear message, never silently mis-read."""
import re

import pytest

from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.errors import ConfigError

from conftest import SLO_YAML

LADDER = SLO_YAML[SLO_YAML.index("burn_rate_ladder:") : SLO_YAML.index("missing_history:")]
SERVICES = SLO_YAML[SLO_YAML.index("services:") : SLO_YAML.index("exclusions:")]


def _load(tmp_path, old: str, new: str):
    text = SLO_YAML.replace(old, new, 1)
    assert text != SLO_YAML, f"test setup: '{old}' not found"
    path = tmp_path / "slo.yaml"
    path.write_text(text, encoding="utf-8")
    return load_slo_config(path)


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("0.999", "1.0", "objective must be between 0 and 1"),
        ("0.999", "99.9", "objective must be between 0 and 1"),
        ("window_days: 30", "window_days: 0", "window_days must be positive"),
        ("window_days: 30", "window_days: 0.5", "whole number"),
        ("factor: 14.4", "factor: -1", "factor must be positive"),
        ("short: 5m", "short: 0m", "longer than zero"),
        ("short: 5m", "short: 2h", "short window must be shorter"),
        ("short: 5m", "short: 5 minutes", "is not a duration"),
        ("tier: 2,", "tier: 1,", "tier numbers must be unique"),
        (LADDER, "burn_rate_ladder: []\n", "at least one tier"),
        (SERVICES, "services: {}\n", "at least one service"),
        ("is_canary: true", 'is_canary: "true"', "must be true or false without quotes"),
        ("is_canary: true", "is_canary: 1", "must be true or false without quotes"),
        ("attempt_number_gt: 1", 'attempt_number_gt: "1"', "must be a number"),
        ("attempt_number_gt: 1", "attempt_number_gt: true", "must be a number"),
        ("is_canary: true", "is_canry: true", "unknown request field 'is_canry'"),
        ("attempt_number_gt: 1", "route_gt: 1", "not a number"),
        ("edge_path: true", 'edge_path: "false"', "true or false without quotes"),
        ("enabled: true", 'enabled: "false"', "true or false without quotes"),
        ("rate_held", "guess", "missing_history must be one of"),
        ('"+06:00"', '"Asia/Dhaka"', "timezone display must look like +06:00"),
        ("exclusions:", "exclusionz:", "unknown configuration key"),
        ("    objective: 0.999\n", "", "missing configuration value"),
        ("id: retried-attempt", "id: canary-route", "ids must be unique"),
    ],
)
def test_mistakes_are_refused_with_a_clear_message(tmp_path, old, new, message):
    with pytest.raises(ConfigError, match=re.escape(message)):
        _load(tmp_path, old, new)


def test_unreadable_yaml_is_refused(tmp_path):
    path = tmp_path / "slo.yaml"
    path.write_text("services: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot read"):
        load_slo_config(path)


def test_missing_file_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_slo_config(tmp_path / "missing.yaml")


def test_rules_combine_conditions_and_describe_themselves(tmp_path):
    config = _load(tmp_path, "match: { is_canary: true }", "match: { is_canary: true, attempt_number_gt: 1 }")
    assert config.exclusions[0].describe() == "is_canary = true and attempt_number > 1"


def test_ladder_is_ordered_by_tier_whatever_the_file_order(tmp_path):
    reversed_ladder = "burn_rate_ladder:\n" + "".join(reversed(LADDER.splitlines(keepends=True)[1:]))
    config = _load(tmp_path, LADDER, reversed_ladder)
    assert [tier.tier for tier in config.burn_rate_ladder] == [1, 2, 3, 4]
