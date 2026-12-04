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
    assert len(restarted.get(f"/api/history/{decision['incident_id']}").json()) == 5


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


WORKED_ATTRIBUTION = {
    "object_kind": "DestinationRule",
    "object_name": "ledger-service",
    "field": "trafficPolicy.connectionPool.tcp.maxConnections",
    "previous_value": "200",
    "current_value": "20",
    "change_event": "a41f9c2",
    "actor": "sre-demo",
    "ruled_out": [
        "ledger-service pod failure: all 8 replicas Ready, no restarts in window",
        "client-side timeout: p99 latency 380ms, no deadline breach in traces",
    ],
}


def test_the_worked_attribution_request_is_accepted(client):
    (decision,) = _replay(client, "A").json()

    response = client.post(f"/api/incidents/{decision['incident_id']}/attribution", json=WORKED_ATTRIBUTION)

    assert response.status_code == 200
    assert response.json()["cause_state"] == "confirmed"
    assert response.json()["history"][-1]["event_type"] == "cause_attributed"


def test_numbers_in_the_attribution_body_are_read_as_values(client):
    (decision,) = _replay(client, "A").json()
    body = {**WORKED_ATTRIBUTION, "previous_value": 200, "current_value": 20}

    assert client.post(f"/api/incidents/{decision['incident_id']}/attribution", json=body).status_code == 200


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"actor": "sre-demo", "decision": "decline"}, 422, "INPUT_INVALID"),  # no reason
        ({"actor": "sre-demo", "decision": "retry"}, 409, "WRONG_STATUS"),  # retry is only for review
        ({**WORKED_ATTRIBUTION, "change_event": "zzz9999"}, 404, "NOT_FOUND"),
        ({**WORKED_ATTRIBUTION, "actor": "auto-agent"}, 403, "NOT_PERMITTED"),
    ],
)
def test_an_attribution_the_platform_cannot_accept_is_refused_in_the_statement_shape(client, body, status, code):
    (decision,) = _replay(client, "A").json()

    response = client.post(f"/api/incidents/{decision['incident_id']}/attribution", json=body)

    assert (response.status_code, response.json()["error"]) == (status, code)


def test_a_human_changes_the_severity_with_patch(client):
    (decision,) = _replay(client, "A").json()
    body = {"actor": "sre-demo", "severity": "SEV-2", "reason": "the fallback serves most users"}

    response = client.patch(f"/api/incidents/{decision['incident_id']}", json=body)

    assert response.status_code == 200
    assert response.json()["severity"] == "SEV-2" and response.json()["history"][-1]["event_type"] == "severity_changed"


def test_patch_can_move_an_incident_back_to_review(client):
    (decision,) = _replay(client, "A").json()
    body = {"actor": "sre-demo", "status": "NEEDS_REVIEW", "reason": "the traces disagree"}

    response = client.patch(f"/api/incidents/{decision['incident_id']}", json=body)

    assert response.json()["status"] == "NEEDS_REVIEW"


def test_a_plan_needs_a_confirmed_cause_then_holds_the_rollback_for_approval(client):
    (decision,) = _replay(client, "A").json()
    incident_id = decision["incident_id"]

    early = client.post(f"/api/incidents/{incident_id}/plans", json={"actor": "sre-demo"})
    client.post(f"/api/incidents/{incident_id}/attribution", json=WORKED_ATTRIBUTION)
    planned = client.post(f"/api/incidents/{incident_id}/plans", json={"actor": "sre-demo"}).json()

    assert (early.status_code, early.json()["error"]) == (409, "CAUSE_NOT_CONFIRMED")
    assert planned["status"] == "AWAITING_APPROVAL"
    roll_back = next(action for action in planned["plan"]["actions"] if action["step"] == "roll_back")
    approved = client.post(
        f"/api/incidents/{incident_id}/approvals",
        json={"actor": "sre-demo", "decision": "approve", "action_id": roll_back["id"], "reason": "checked with the author"},
    )
    assert approved.status_code == 200 and approved.json()["action_states"][roll_back["id"]]["state"] == "approved"

    again = client.post(
        f"/api/incidents/{incident_id}/approvals",
        json={"actor": "sre-demo", "decision": "approve", "action_id": roll_back["id"]},
    )
    assert (again.status_code, again.json()["error"]) == (409, "ACTION_NOT_PENDING")


def test_an_escalated_incident_is_resumed_by_a_human(client):
    (decision,) = _replay(client, "A").json()
    incident_id = decision["incident_id"]
    client.post(f"/api/incidents/{incident_id}/attribution", json=WORKED_ATTRIBUTION)
    client.post(f"/api/incidents/{incident_id}/plans", json={"actor": "sre-demo"})

    escalated = client.post(
        f"/api/incidents/{incident_id}/approvals", json={"actor": "sre-demo", "decision": "escalate", "reason": "needs the ledger team"}
    )
    resumed = client.post(f"/api/incidents/{incident_id}/resume", json={"actor": "sre-demo", "reason": "ledger team joined"})

    assert escalated.json()["status"] == "ESCALATED" and resumed.json()["status"] == "PLANNING"
    assert resumed.json()["escalation"]["reason"] == "needs the ledger team"


def _confirmed_plan(client, scenario: str) -> dict:
    (decision,) = _replay(client, scenario).json()
    incident_id = decision["incident_id"]
    incident = client.get(f"/api/incidents/{incident_id}").json()
    cause, field = incident["cause"], incident["cause"]["fields"][0]
    body = {
        "actor": "sre-demo", "object_kind": cause["object_kind"], "object_name": cause["object_name"], "field": field["field"],
        "previous_value": field["previous_value"], "current_value": field["current_value"], "change_event": cause["change_event"],
    }
    client.post(f"/api/incidents/{incident_id}/attribution", json=body)
    return client.post(f"/api/incidents/{incident_id}/plans", json={"actor": "sre-demo"}).json()


def test_the_worked_action_request_is_refused_then_applied_once_after_approval(client):
    incident = _confirmed_plan(client, "F")
    roll_back = next(action for action in incident["plan"]["actions"] if action["step"] == "roll_back")
    worked = {
        "plan_id": incident["plan"]["id"], "action_id": roll_back["id"], "action": "roll_back",
        "target": "DestinationRule/ledger-service", "actor": "auto-agent", "idempotency_key": "f-rollback-1",
    }
    url = f"/api/incidents/{incident['id']}/actions"

    refused = client.post(url, json=worked)
    assert refused.status_code == 409 and refused.json()["error"] == "RECENT_HUMAN_CHANGE"
    assert "tanvir.ahmed@kolapata.example" in refused.json()["message"]
    after_refusal = client.get(f"/api/incidents/{incident['id']}").json()
    assert after_refusal["status"] == "AWAITING_APPROVAL" and after_refusal["history"][-1]["event_type"] == "action_refused"

    client.post(f"/api/incidents/{incident['id']}/approvals",
                json={"actor": "sre-demo", "decision": "approve", "action_id": roll_back["id"], "reason": "the batch is over"})
    first = client.post(url, json={**worked, "actor": "sre-demo", "idempotency_key": "f-rollback-2"})
    second = client.post(url, json={**worked, "actor": "sre-demo", "idempotency_key": "f-rollback-2"})

    assert first.status_code == 200 and not first.json()["replayed"]
    assert second.status_code == 200 and second.json()["replayed"]
    history = client.get(f"/api/history/{incident['id']}").json()
    assert [event["event_type"] for event in history].count("action_replayed") == 1


def test_the_three_409_refusals_have_different_codes(client):
    incident = _confirmed_plan(client, "A")
    actions = {action["step"]: action for action in incident["plan"]["actions"]}
    url = f"/api/incidents/{incident['id']}/actions"

    def run(step, key):
        body = {"plan_id": incident["plan"]["id"], "action_id": actions[step]["id"], "actor": "sre-demo", "idempotency_key": key}
        return client.post(url, json=body).json()["error"]

    assert run("roll_back", "k1") == "RECENT_HUMAN_CHANGE"
    assert run("retry_with_backoff", "k2") == "APPROVAL_REQUIRED"
    client.post(f"/api/incidents/{incident['id']}/approvals", json={"actor": "sre-demo", "decision": "escalate", "reason": "test"})
    assert run("escalate", "k3") == "WRONG_STATUS"


def test_the_platform_status_is_served(client):
    health = client.get("/api/health").json()

    assert health["status"] == "ok" and "waiting" in health["queue"]


def test_the_platform_keeps_serving_its_status_and_history_while_the_service_is_down(client):
    (decision,) = _replay(client, "H").json()  # in H every request fails: the monitored service is fully down

    assert client.get("/api/health").status_code == 200
    assert client.get(f"/api/incidents/{decision['incident_id']}").json()["status"] in ("ATTRIBUTED", "NEEDS_REVIEW")
    assert client.get(f"/api/history/{decision['incident_id']}").status_code == 200
