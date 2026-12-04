"""The incident routes end to end, in the statement's error shape (Sections 11 and 12)."""
import pytest
from fastapi.testclient import TestClient

from chabagan.adapters.api import create_app
from chabagan.settings import PROJECT_ROOT, Settings


def _client(database, config_path) -> TestClient:
    # No agent file: the rules read the evidence, so no test calls a model.
    settings = Settings(database_path=database, slo_config_path=config_path, fixtures_dir=PROJECT_ROOT / "fixtures")
    return TestClient(create_app(settings))


@pytest.fixture
def client(fresh_database, config_path):
    return _client(fresh_database, config_path)


def _replay(client, scenario: str, actor: str = "sre-demo"):
    return client.post("/api/replays", json={"dataset": f"corrected/{scenario}", "actor": actor})


def test_a_replay_opens_an_incident_the_page_can_list_and_open(client):
    (decision,) = _replay(client, "A").json()

    listed = client.get("/api/incidents").json()
    incident = client.get(f"/api/incidents/{decision['incident_id']}").json()

    assert decision["opened"] and decision["notify"] == "page"
    assert [item["id"] for item in listed] == [decision["incident_id"]]
    assert incident["status"] == "ATTRIBUTED" and incident["cause"]["object"] == "DestinationRule/ledger-service"
    assert [event["event_type"] for event in incident["history"]][:2] == ["incident_detected", "indicator_computed"]


def test_incidents_survive_a_restart_of_the_api(fresh_database, config_path):
    (decision,) = _replay(_client(fresh_database, config_path), "A").json()

    restarted = _client(fresh_database, config_path)

    assert restarted.get(f"/api/incidents/{decision['incident_id']}").status_code == 200
    assert len(restarted.get(f"/api/history/{decision['incident_id']}").json()) == 4


def test_the_list_filters_by_status_severity_and_service(client):
    _replay(client, "A")
    _replay(client, "E")

    assert len(client.get("/api/incidents", params={"status": "NEEDS_REVIEW"}).json()) == 1
    assert client.get("/api/incidents", params={"service": "kyc-service"}).json() == []


@pytest.mark.parametrize(
    "path, code",
    [("/api/incidents/INC-404", "NOT_FOUND"), ("/api/history/INC-404", "NOT_FOUND")],
)
def test_an_unknown_identifier_is_a_404_in_the_statement_shape(client, path, code):
    response = client.get(path)

    assert response.status_code == 404
    assert set(response.json()) == {"error", "message", "detail"} and response.json()["error"] == code


def test_a_role_without_permission_gets_a_403_naming_who_holds_it(client):
    response = _replay(client, "A", actor="owner-demo")

    assert response.status_code == 403
    assert "sre_on_call" in response.json()["detail"]


def test_the_demo_accounts_are_listed(client):
    accounts = client.get("/api/accounts").json()["accounts"]

    assert {"sre-demo", "auto-agent"} <= {account["id"] for account in accounts}
