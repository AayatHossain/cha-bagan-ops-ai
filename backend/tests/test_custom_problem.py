"""A problem typed into a form: the platform builds its telemetry and judges it with its own rules."""
import pytest
from fastapi.testclient import TestClient

from chabagan.adapters.api import create_app
from chabagan.settings import PROJECT_ROOT, Settings

BASE = "corrected/A"


@pytest.fixture
def client(fresh_database, config_path):
    # No agent file: the rules read the evidence, so no test calls a model.
    settings = Settings(database_path=fresh_database, slo_config_path=config_path, fixtures_dir=PROJECT_ROOT / "fixtures")
    return TestClient(create_app(settings))


def _make(client, **changes):
    form = client.get("/api/custom-problems/options", params={"base": BASE}).json()["starting_values"]
    return client.post("/api/custom-problems", json={**form, "base_dataset": BASE, **changes})


def _replay(client, dataset_id: str):
    (decision,) = client.post("/api/replays", json={"dataset": dataset_id, "actor": "sre-demo"}).json()
    incident = client.get(f"/api/incidents/{decision['incident_id']}").json() if decision["opened"] else None
    return decision, incident


def _roll_back_guards(client, incident) -> dict:
    """Confirm the proposed cause, plan the fix, and return the guards that stopped the roll back, with their outcome."""
    cause, field = incident["cause"], incident["cause"]["fields"][0]
    client.post(f"/api/incidents/{incident['id']}/attribution", json={
        "actor": "sre-demo", "object_kind": cause["object_kind"], "object_name": cause["object_name"], "field": field["field"],
        "previous_value": field["previous_value"], "current_value": field["current_value"], "change_event": cause["change_event"]})
    planned = client.get(f"/api/incidents/{incident['id']}").json()
    if not planned.get("plan"):
        planned = client.post(f"/api/incidents/{incident['id']}/plans", json={"actor": "sre-demo"}).json()
    roll_back = next(action for action in planned["plan"]["actions"] if action["step"] == "roll_back")
    return {result["guard"]: result["outcome"] for result in roll_back["gate"]["results"] if result["outcome"] != "pass"}


def test_the_form_offers_the_scenario_s_upstreams_and_its_own_last_change(client):
    options = client.get("/api/custom-problems/options", params={"base": BASE}).json()

    assert options["caller"] == "payments-api"
    assert "ledger-service" in options["upstreams"] and "payments-api" not in options["upstreams"]
    assert options["starting_values"]["upstream"] == "ledger-service"


def test_a_lowered_limit_on_another_upstream_is_named_as_the_cause(client):
    made = _make(client, upstream="kyc-service", old_value=150, new_value=10, failing_percent=30).json()

    decision, incident = _replay(client, made["id"])

    assert made["reading"] == "custom"
    assert decision["opened"]
    assert incident["cause"]["object"] == "DestinationRule/kyc-service"


def test_a_raised_limit_cannot_be_the_cause(client):
    made = _make(client, upstream="kyc-service", old_value=20, new_value=200, failing_percent=30).json()

    _, incident = _replay(client, made["id"])

    assert incident["status"] == "NEEDS_REVIEW"


def test_no_failures_open_no_incident(client):
    made = _make(client, failing_percent=0).json()

    decision, _ = _replay(client, made["id"])

    assert not decision["opened"]


def test_an_invalid_form_is_refused_with_the_field_named(client):
    response = _make(client, upstream="no-such-service")

    assert response.status_code == 422
    assert "upstream" in response.json()["message"]


def test_a_human_change_made_minutes_ago_holds_the_roll_back(client):
    _, incident = _replay(client, _make(client, minutes_ago=4).json()["id"])

    assert "human-change" in _roll_back_guards(client, incident)


@pytest.mark.parametrize("changes", [{"minutes_ago": 90}, {"author": "deploy-bot@example.com"}])
def test_an_older_or_automated_change_is_not_held_for_a_human(client, changes):
    _, incident = _replay(client, _make(client, **changes).json()["id"])

    assert "human-change" not in _roll_back_guards(client, incident)


def test_a_declared_emergency_holds_the_roll_back(client):
    _, incident = _replay(client, _make(client, minutes_ago=90, message="EMERGENCY-77: cap the pool").json()["id"])

    assert _roll_back_guards(client, incident).get("emergency-change") == "hold"


def test_a_self_healing_controller_refuses_a_direct_roll_back(client):
    _, incident = _replay(client, _make(client, minutes_ago=90, self_heal=True).json()["id"])

    assert _roll_back_guards(client, incident).get("self-heal-controller") == "refuse"


def test_the_same_seed_gives_the_same_telemetry(client):
    first, second = _make(client, seed=7).json(), _make(client, seed=7).json()

    assert first["id"] != second["id"]
    def indicator(made):
        return client.get("/api/observe", params={"dataset": made["id"]}).json()["services"][0]["indicator"]

    assert indicator(first) == indicator(second)
