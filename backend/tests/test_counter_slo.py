"""Step 18: SLOs read from 72 hours of one-minute counters (statement R8)."""
from dataclasses import replace
from datetime import timedelta

import pytest

from chabagan.adapters.advanced_fixtures import ADVANCED, VARIANT, read_advanced
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.counter_slo.config import TIMESLICES
from chabagan.core.counter_slo.evaluate import NO_DATA, WARNING, evaluate
from chabagan.core.counter_slo.export import openslo, prometheus_rules
from chabagan.core.counter_slo.series import increases
from chabagan.settings import shipped_config

from conftest import FIXTURES_DIR

GAP = (3920, 3921)


@pytest.fixture(scope="module")
def config():
    return load_slo_config(shipped_config("slo.yaml"))


def _results(config, reading: str, name: str, slos=None) -> dict:
    series = read_advanced(FIXTURES_DIR, reading, name).counter_series
    found = evaluate(slos or config.counter_slos, config.burn_rate_ladder, list(series), series[0].start, series[0].step_seconds)
    return {(item.sli_id, item.label): item for item in found}, series[0].start


def _alerts(result, name: str):
    return [alert for alert in result.alerts if alert.name == name]


def test_a_counter_reset_is_never_a_negative_increase_and_a_gap_is_no_data():
    steps, resets = increases((10.0, 15.0, None, None, 21.0, 3.0, 7.0))

    assert steps == [0.0, 5.0, None, None, 6.0, 3.0, 4.0] and resets == 1


def test_the_no_data_alert_fires_during_the_scrape_gap_and_clears_after_it(config):
    results, start = _results(config, ADVANCED, "I")

    (gap,) = _alerts(results[("payments-availability", None)], NO_DATA)
    assert gap.start == start + timedelta(minutes=GAP[0]) and gap.end == start + timedelta(minutes=GAP[1] + 1)


def test_one_merchant_failing_completely_pages_inside_a_healthy_total(config):
    results, start = _results(config, ADVANCED, "N")

    merchant, total = results[("merchant-availability", "M-1007")], results[("payments-availability", None)]
    assert merchant.status == "page" and total.status == "ok"
    first_page = min(alert.start for alert in merchant.alerts if alert.action == "page")
    assert first_page - start < timedelta(minutes=4200 + 10)  # it starts failing at point 4200


def test_in_n_the_latency_slo_fires_and_availability_does_not(config):
    results, _start = _results(config, ADVANCED, "N")

    assert results[("charge-latency", None)].status in ("warning", "ticket", "page")
    assert _alerts(results[("charge-latency", None)], WARNING)[-1].end is None
    assert results[("payments-availability", None)].status == "ok"


def test_queueing_shows_on_latency_before_the_first_503(config):
    results, _start = _results(config, VARIANT, "latency-queueing")

    latency, availability = results[("charge-latency", None)], results[("payments-availability", None)]
    assert latency.onset < availability.onset
    assert _alerts(latency, WARNING)[-1].start < _alerts(availability, WARNING)[-1].start


def test_a_single_failure_on_a_quiet_route_never_pages(config):
    results, _start = _results(config, ADVANCED, "I")

    payout = results[("payout-availability", None)]
    assert payout.bad >= 1 and payout.guarded_minutes > 0
    assert not [alert for alert in payout.alerts if alert.action == "page"]


def test_the_incident_pages_through_the_ladder(config):
    results, start = _results(config, ADVANCED, "I")

    availability = results[("payments-availability", None)]
    tier_one = _alerts(availability, "tier 1")[-1]
    assert availability.status == "page" and tier_one.end is None
    assert availability.onset == start + timedelta(minutes=4290)


def test_timeslices_count_bad_minutes_instead_of_bad_requests(config):
    occurrences, _ = _results(config, ADVANCED, "I")
    timeslices, _ = _results(config, ADVANCED, "I", replace(config.counter_slos, budgeting_method=TIMESLICES))

    assert timeslices[("payments-availability", None)].budgeting == TIMESLICES
    assert timeslices[("payments-availability", None)].budget_consumed != occurrences[("payments-availability", None)].budget_consumed


def test_changing_an_objective_recomputes_from_the_stored_counters(config):
    looser = replace(config.counter_slos, slis=tuple(replace(sli, objective=0.9) if sli.id == "payments-availability" else sli
                                                      for sli in config.counter_slos.slis))
    results, _ = _results(config, ADVANCED, "I", looser)

    assert results[("payments-availability", None)].status == "ok"  # 9% errors fit inside a 10% allowance


def test_the_slos_export_as_openslo_and_prometheus_rules(config):
    documents, rules = openslo(config.counter_slos), prometheus_rules(config.counter_slos, config.burn_rate_ladder)

    assert documents.count("kind: SLO") == len(config.counter_slos.slis) and "target: 0.999" in documents
    assert rules.count("-burn-tier-") == len(config.counter_slos.slis) * len(config.burn_rate_ladder)
    assert rules.count("-no-data") == len(config.counter_slos.slis) and 'pod=""' in rules
