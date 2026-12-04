"""R1, Appendix A.3: the indicator read from the labelled counters alone, beside the request rows."""
import json
from pathlib import Path

import pytest

from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.errors import ConfigError
from chabagan.core.indicator import compute_indicator
from chabagan.core.metric_indicator import read_metric_path
from chabagan.core.model import MetricSeries
from chabagan.core.slo_config import ServiceSlo

from conftest import SLO_YAML
from factories import START, request

CASES = json.loads((Path(__file__).parent / "acceptance" / "cases-part1.json").read_text(encoding="utf-8"))["cases"]
SCENARIOS = [case["id"] for case in CASES]


@pytest.mark.parametrize("reading", ["part1", "corrected"])
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_both_paths_give_the_same_numbers(config, observe_payments, scenario, reading):
    path = observe_payments(config, scenario, reading).metric_path

    assert path is not None
    assert path.agrees, [figure for figure in path.figures if not figure.agrees]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_the_counters_alone_reach_the_organizers_numbers(config, observe_payments, case):
    indicator = observe_payments(config, case["id"]).metric_path.indicator

    assert (indicator.total_requests, indicator.raw_errors) == (case["requests"], case["raw_errors"])
    if "user_visible" in case:
        expected = case["user_visible"]
        assert (indicator.user_visible_errors, indicator.user_visible_total) == (expected["errors"], expected["total"])
    removed = {effect.rule_id: effect.matched for effect in indicator.exclusions}
    for rule_id, count in case.get("excluded", {}).items():
        assert removed[rule_id] == count


# ---- Made-up counters: other names, other values, nothing from the fixtures. ----

SERVICE = ServiceSlo(service="shop-api", edge_path=True, measured_at="front-door", objective=0.999, window_days=30)


def counter(record_id: str, name: str, value: float, **labels: str) -> MetricSeries:
    return MetricSeries(id=record_id, name=name, labels=labels, window_start=START, window_end=START, value=value)


def edge(record_id: str, name: str, value: float, **labels: str) -> MetricSeries:
    return counter(record_id, name, value, service="shop-api", source="front-door", **labels)


def metric_path(series, requests=(), config_text=SLO_YAML, tmp_path=None):
    path = tmp_path / "slo.yaml"
    path.write_text(config_text, encoding="utf-8")
    config = load_slo_config(path)
    from_requests = compute_indicator(list(requests), config.exclusions)
    return read_metric_path(SERVICE, config.exclusions, config.metric_path, series, from_requests)


def test_a_breakdown_is_not_counted_twice(tmp_path):
    series = [
        edge("t", "http_requests_total", 1000),
        edge("t1", "http_requests_total", 900, rollout="stable"),
        edge("t2", "http_requests_total", 100, rollout="canary"),
        edge("e", "http_requests_errors_total", 110),
        edge("e1", "http_requests_errors_total", 10, rollout="stable"),
        edge("e2", "http_requests_errors_total", 100, rollout="canary"),
    ]

    indicator = metric_path(series, tmp_path=tmp_path).indicator

    assert (indicator.total_requests, indicator.raw_errors) == (1000, 110)
    assert (indicator.user_visible_total, indicator.user_visible_errors) == (900, 10)


def test_switching_a_rule_off_puts_its_requests_back(tmp_path):
    series = [edge("t", "http_requests_total", 1000), edge("e", "http_requests_errors_total", 100, rollout="canary")]
    series.append(edge("t2", "http_requests_total", 100, rollout="canary"))
    text = SLO_YAML.replace("enabled: true\n    match: { is_canary: true }", "enabled: false\n    match: { is_canary: true }")

    indicator = metric_path(series, config_text=text, tmp_path=tmp_path).indicator

    assert (indicator.user_visible_total, indicator.user_visible_errors) == (1000, 100)


def test_a_label_only_on_the_error_counter_marks_failed_requests(tmp_path):
    series = [
        edge("t", "http_requests_total", 1000),
        edge("e1", "http_requests_errors_total", 300, status="429"),
        edge("e2", "http_requests_errors_total", 7, status="503"),
    ]

    path = metric_path(series, tmp_path=tmp_path)

    assert (path.indicator.user_visible_total, path.indicator.user_visible_errors) == (700, 7)
    assert any("not split by" in note for note in path.notes)


def test_retries_come_from_their_own_counter_and_are_added_back_when_the_rule_is_off(tmp_path):
    series = [
        edge("t", "http_requests_total", 1000),
        edge("e", "http_requests_errors_total", 40),
        counter("r", "envoy_cluster_upstream_rq_retry", 80, workload="shop-api"),
        counter("s", "envoy_cluster_upstream_rq_retry_success", 0, workload="shop-api"),
        counter("x", "envoy_cluster_upstream_rq_retry", 999, workload="another-api"),
    ]

    path = metric_path(series, tmp_path=tmp_path)
    retries = next(effect for effect in path.indicator.exclusions if effect.rule_id == "retried-attempt")

    assert (path.indicator.total_requests, path.indicator.raw_errors) == (1080, 120)
    assert (path.indicator.user_visible_total, path.indicator.user_visible_errors) == (1000, 40)
    assert retries.error_rate_without == pytest.approx(120 / 1080)


def test_a_difference_between_the_paths_is_flagged(tmp_path):
    requests = [request(n, failed=n < 3, service="shop-api") for n in range(10)]
    series = [edge("t", "http_requests_total", 10), edge("e", "http_requests_errors_total", 5)]

    path = metric_path(series, requests, tmp_path=tmp_path)

    assert not path.agrees
    (differs,) = [figure for figure in path.figures if not figure.agrees and figure.name == "user-visible errors"]
    assert (differs.from_requests, differs.from_counters, differs.series_ids) == (3, 5, ("e",))


def test_a_counter_from_another_measuring_point_is_ignored(tmp_path):
    series = [counter("t", "http_requests_total", 10, service="shop-api", source="somewhere-else")]

    assert metric_path(series, tmp_path=tmp_path) is None


def test_a_counter_mapping_needs_exactly_one_kind(tmp_path):
    text = SLO_YAML.replace(
        "counters: { label: { rollout: canary } }",
        "counters: { label: { rollout: canary }, extra_attempts: some_counter }",
    )
    path = tmp_path / "slo.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match="either 'label' or 'extra_attempts'"):
        load_slo_config(path)
