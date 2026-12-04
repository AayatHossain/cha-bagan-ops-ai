"""The HTTP API end to end, against the stored fixtures."""
import pytest
from fastapi.testclient import TestClient

from chabagan.adapters.api import create_app
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.settings import PROJECT_ROOT, Settings


@pytest.fixture
def client(database_path, config_path):
    settings = Settings(database_path=database_path, slo_config_path=config_path, fixtures_dir=PROJECT_ROOT / "fixtures")
    return TestClient(create_app(settings))


def _burn(client, dataset: str) -> dict:
    return client.get("/api/observe", params={"dataset": dataset}).json()["services"][0]["burn"]


def test_observe_reports_indicator_budget_and_ladder(client):
    response = client.get("/api/observe", params={"dataset": "part1/B"})
    assert response.status_code == 200

    service = response.json()["services"][0]
    assert service["indicator"]["user_visible_errors"] == 181
    assert service["indicator"]["exclusions"][0] == {
        "id": "canary-route",
        "enabled": True,
        "match": "is_canary = true",
        "matched": 4080,
        "matched_errors": 4080,
        "error_rate_without": pytest.approx(4261 / 30000),
    }
    assert [tier["long"]["window"] for tier in service["burn"]["tiers"]] == ["1h", "6h", "1d", "3d"]


def test_editing_the_config_file_recomputes_without_reingesting(client, config_path):
    assert _burn(client, "part1/A")["fired_tiers"] == [1, 2, 3, 4]

    config_path.write_text(config_path.read_text(encoding="utf-8").replace("0.999", "0.99"), encoding="utf-8")

    burn = _burn(client, "part1/A")
    assert burn["burn_rate"] == pytest.approx(14.2, rel=0.01)
    assert burn["fired_tiers"] == [2, 3, 4]


def test_unknown_dataset_is_reported_not_substituted(client):
    response = client.get("/api/observe", params={"dataset": "part1/Z"})

    assert response.status_code == 404
    assert response.json()["error"] == "DATASET_NOT_FOUND"


def test_invalid_config_is_explained(client, config_path):
    config_path.write_text(config_path.read_text(encoding="utf-8").replace("rate_held", "guess"), encoding="utf-8")
    response = client.get("/api/observe", params={"dataset": "part1/A"})

    assert response.status_code == 500
    assert response.json()["error"] == "CONFIG_INVALID"
    assert "missing_history" in response.json()["message"]


def test_shipped_config_file_is_valid():
    config = load_slo_config(PROJECT_ROOT / "config" / "slo.yaml")
    assert config.services and config.burn_rate_ladder
    # Statement Section 17, item 11: the two slowest tiers raise a ticket, not a page.
    assert [tier.action for tier in config.burn_rate_ladder] == ["page", "page", "ticket", "ticket"]


def test_missing_input_uses_the_statement_error_body(client):
    response = client.get("/api/observe")

    assert response.status_code == 422
    assert set(response.json()) == {"error", "message", "detail"}
    assert response.json()["error"] == "INPUT_INVALID"
    assert "dataset" in response.json()["message"]


def test_unknown_route_uses_the_statement_error_body(client):
    response = client.get("/api/nothing-here")
    assert response.status_code == 404
    assert set(response.json()) == {"error", "message", "detail"}


def test_changing_the_budget_window_moves_the_budget_not_the_burn_rate(client, config_path):
    before = client.get("/api/observe", params={"dataset": "part1/A"}).json()["services"][0]
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace("window_days: 30", "window_days: 7"), encoding="utf-8"
    )
    after = client.get("/api/observe", params={"dataset": "part1/A"}).json()["services"][0]

    assert after["burn"]["burn_rate"] == before["burn"]["burn_rate"]
    assert after["error_budget"]["budget_requests"] == pytest.approx(before["error_budget"]["budget_requests"] * 7 / 30)


def test_changing_a_ladder_window_moves_the_tier_decision(client, config_path):
    # With clean_prior, tier 1's 1h window holds 5 minutes of data: 11.8x, below 14.4x.
    text = config_path.read_text(encoding="utf-8").replace("rate_held", "clean_prior")
    config_path.write_text(text, encoding="utf-8")
    assert 1 not in _burn(client, "part1/A")["fired_tiers"]

    # Shorten tier 1's long window to 10 minutes: half covered, 71x, so it fires.
    config_path.write_text(text.replace("long: 1h, short: 5m", "long: 10m, short: 5m"), encoding="utf-8")
    burn = _burn(client, "part1/A")
    assert burn["tiers"][0]["long"]["window"] == "10m"
    assert 1 in burn["fired_tiers"]


def test_a_quoted_boolean_in_the_config_is_refused_not_ignored(client, config_path):
    text = config_path.read_text(encoding="utf-8").replace("is_canary: true", 'is_canary: "true"')
    config_path.write_text(text, encoding="utf-8")

    response = client.get("/api/observe", params={"dataset": "corrected/B"})
    assert response.status_code == 500
    assert response.json()["error"] == "CONFIG_INVALID"


def test_observe_reports_the_health_of_excluded_traffic(client):
    service = client.get("/api/observe", params={"dataset": "corrected/D"}).json()["services"][0]

    assert service["excluded_traffic"]["retries"] == {
        "attempts": 32400,
        "retries": 2400,
        "failed_attempts": 3600,
        "failed_requests": 1200,
        "failed_attempt_rate": pytest.approx(0.111, abs=0.0005),
        "attempts_per_failed_request": 3,
        "load_amplification": pytest.approx(1.08),
        "counters": [
            {
                "name": "envoy_cluster_upstream_rq_total",
                "series_ids": ["MET-D1"],
                "value": 32400,
                "counted_from_requests": 32400,
                "agrees": True,
            },
            {
                "name": "envoy_cluster_upstream_rq_retry",
                "series_ids": ["MET-D2"],
                "value": 2400,
                "counted_from_requests": 2400,
                "agrees": True,
            },
        ],
    }
    assert service["excluded_traffic"]["canary"] == {"requests": 0, "errors": 0, "error_rate": 0}
    assert service["excluded_traffic"]["shedding"] == {"requests": 32400, "shed": 0, "shed_rate": 0}


def test_observe_lists_the_services_that_have_no_indicator(client):
    report = client.get("/api/observe", params={"dataset": "corrected/A"}).json()
    others = {service["service"]: service for service in report["other_services"]}

    assert "payments-api" not in others
    # Off the edge request path: no user-visible indicator, internal metrics only.
    assert others["settlement-service"]["edge_path"] is False
    assert others["settlement-service"]["internal_metrics"] == []
    # On the path, but the dataset holds no request observations for it.
    assert others["ledger-service"]["edge_path"] is True
    assert others["ledger-service"]["requests"] == 0
    assert "envoy_cluster_upstream_cx_overflow" in {m["name"] for m in others["ledger-service"]["internal_metrics"]}


def test_a_configured_service_with_no_requests_is_reported_as_no_data(client, config_path):
    # The service has another name in the data, as when a judge renames identifiers.
    config_path.write_text(config_path.read_text(encoding="utf-8").replace("payments-api", "pay-core"), encoding="utf-8")
    report = client.get("/api/observe", params={"dataset": "corrected/A"}).json()

    assert report["services"][0]["service"] == "pay-core"
    assert report["services"][0]["has_data"] is False
    # The requests are not lost: the directory shows which service holds them.
    stored = {service["service"]: service["requests"] for service in report["other_services"]}
    assert stored["payments-api"] == 30000


def test_a_service_with_requests_has_data(client):
    assert client.get("/api/observe", params={"dataset": "corrected/E"}).json()["services"][0]["has_data"] is True
