"""Step 21: fix through Git as a Saga (statement R11), on the three GitOps variants."""
from datetime import datetime, timedelta, timezone

import pytest

from chabagan.adapters.advanced_fixtures import VARIANT, read_advanced
from chabagan.adapters.git_saga_store import SqliteGitSagaStore
from chabagan.adapters.local_git import LocalGitRepository
from chabagan.adapters.roles_config import load_roles
from chabagan.adapters.safety_config import load_safety_config
from chabagan.core.git_remediation import saga
from chabagan.core.git_remediation.git_fix import FixInputs, GitFixService
from chabagan.core.git_remediation.reconcile import predict_revert
from chabagan.core.git_remediation.revert_plan import PlanError, plan_field_revert
from chabagan.core.git_remediation.sync_windows import parse_windows
from chabagan.core.incidents.errors import NotFound, NotPermitted
from chabagan.core.planning.guards import HELD, PASS, REFUSE
from chabagan.settings import shipped_config

from conftest import FIXTURES_DIR

MAX_CONNECTIONS = "trafficPolicy.connectionPool.tcp.maxConnections"
PENDING_REQUESTS = "trafficPolicy.connectionPool.http.http1MaxPendingRequests"
LEDGER = "destinationrules/ledger-service.yaml"


def _inputs(name: str) -> FixInputs:
    contents = read_advanced(FIXTURES_DIR, VARIANT, name)
    return FixInputs(
        dataset_id=contents.dataset.id, now=contents.dataset.window_end, revisions=contents.config_revisions,
        changes=contents.change_records, controllers=contents.controllers,
        windows=parse_windows(contents.context.get("sync_windows") or []), logs=contents.log_lines,
    )


@pytest.fixture
def service(tmp_path):
    roles, safety = load_roles(shipped_config("roles.yaml")), load_safety_config(shipped_config("safety.yaml"))
    return GitFixService(lambda dataset_id: LocalGitRepository(tmp_path / dataset_id.replace("/", "_")),
                         SqliteGitSagaStore(tmp_path / "sagas.db"), lambda: roles, lambda: safety)


def _repository(service, inputs) -> LocalGitRepository:
    return service.repository_for(inputs.dataset_id)


def _steps(state) -> dict:
    return {step["name"]: step["status"] for step in state["steps"]}


def test_a_revert_conflict_is_solved_as_a_field_level_change_that_keeps_the_emergency_commit(service):
    inputs = _inputs("gitops-revert-conflict")

    analysis = service.analyse(inputs, "a41f9c2")

    plan = analysis["plan"]
    assert [(edit.field, edit.live_value, edit.restore_value) for edit in plan.edits] == [(MAX_CONNECTIONS, "20", "200")]
    (kept,) = plan.kept
    assert (kept.commit, kept.emergency, kept.change_record, kept.field) == ("f3e8d21", True, "CHG-2207", PENDING_REQUESTS)
    assert "f3e8d21" in plan.plain_revert_risk and "CHG-2207" in plan.plain_revert_risk
    assert analysis["plain_revert_conflicts"] == [LEDGER]  # a real `git revert` of a41f9c2 conflicts


def test_the_saga_waits_for_a_person_then_merges_syncs_and_verifies(service):
    inputs = _inputs("gitops-revert-conflict")

    state = service.start(inputs, "a41f9c2", "auto-agent")  # the platform may propose and open the pull request
    assert state["status"] == saga.WAITING and _steps(state)["approval_and_ci"] == saga.WAITING
    assert "autonomy L1" in state["steps"][2]["detail"]
    with pytest.raises(NotPermitted):
        service.approve(state["id"], inputs, "auto-agent", "I am sure")

    state = service.approve(state["id"], inputs, "sre-demo", "field-level change keeps CHG-2207")

    assert state["status"] == saga.COMPLETED and set(_steps(state).values()) == {saga.DONE}
    live = _repository(service, inputs).values(LEDGER)
    assert live == {MAX_CONNECTIONS: "200", PENDING_REQUESTS: "10"}  # the emergency value stays
    assert any("Merge pull request #1" in line for line in _repository(service, inputs).log())


def test_an_active_deny_window_is_recognised_and_self_heal_is_not_a_false_refusal(service):
    inputs = _inputs("gitops-sync-window")

    analysis = service.analyse(inputs, "a41f9c2")

    direct = {result["guard"]: result for result in analysis["gate"]["direct"]["results"]}
    assert direct["self-heal-controller"]["outcome"] == PASS and "deny sync window" in direct["self-heal-controller"]["reason"]
    assert direct["sync-window"]["outcome"] == "hold"
    assert analysis["gate"]["direct"]["outcome"] == HELD  # held for a person, not refused
    window_end = datetime(2026, 12, 2, 22, 0, tzinfo=timezone.utc)  # 04:00 in Asia/Dhaka
    assert analysis["sync"]["waiting"] and analysis["sync"]["at"] == window_end.isoformat()


def test_a_merged_fix_waits_for_the_deny_window_to_close_before_it_syncs(service):
    inputs = _inputs("gitops-sync-window")
    state = service.start(inputs, "a41f9c2", "sre-demo")

    state = service.approve(state["id"], inputs, "platform-demo", "merge now, it applies after the window")
    assert state["status"] == saga.WAITING and _steps(state)["sync_confirmed"] == saga.WAITING

    state = service.resume(state["id"], inputs, datetime(2026, 12, 2, 22, 1, tzinfo=timezone.utc))
    assert state["status"] == saga.COMPLETED


def test_flux_will_silently_undo_an_out_of_band_fix_at_its_next_reconcile(service):
    inputs = _inputs("gitops-flux-slow")
    (flux,) = inputs.controllers
    patch = next(change for change in inputs.changes if change.source == "k8s_audit" and change.details.get("verb") == "patch")
    reconcile = next(change for change in inputs.changes if change.details.get("result") == "drift corrected")

    prediction = predict_revert(flux, inputs.changes, patch.at)

    assert prediction.silent and prediction.by == patch.at + timedelta(minutes=10)
    assert patch.at < reconcile.at <= prediction.by  # the data's own reconcile came within the prediction
    refusal = next(result for result in service.analyse(inputs, "a41f9c2")["gate"]["direct"]["results"]
                   if result["guard"] == "self-heal-controller")
    assert refusal["outcome"] == REFUSE and "every 10 minutes" in refusal["reason"] and "silently" in refusal["reason"]


def test_a_failed_fix_undoes_every_step_in_reverse_order(service):
    inputs = _inputs("gitops-revert-conflict")
    state = service.start(inputs, "a41f9c2", "sre-demo")
    state = service.approve(state["id"], inputs, "sre-demo", "ok")

    state = service.report_failure(state["id"], inputs, "sre-demo", "the indicator did not recover")

    assert state["status"] == saga.COMPENSATED
    assert _steps(state) == {"safety_chain": saga.DONE, "open_pull_request": saga.UNDONE, "approval_and_ci": saga.UNDONE,
                             "merge": saga.UNDONE, "sync_confirmed": saga.DONE, "verify": saga.FAILED}
    undone = [step["at"] for step in state["steps"] if step["status"] == saga.UNDONE]
    assert undone == sorted(undone)  # recorded at one moment, in reverse step order
    assert _repository(service, inputs).values(LEDGER)[MAX_CONNECTIONS] == "20"  # the merge was reverted


def test_the_saga_compensates_in_reverse_order():
    order = []
    steps = [saga.SagaStep(name, lambda _c: saga.StepResult(saga.DONE, "ok"), lambda _c, n=name: order.append(n) or n)
             for name in ("one", "two", "three")]
    steps.append(saga.SagaStep("four", lambda _c: saga.StepResult(saga.FAILED, "broken")))
    state = saga.new_state("S-1", steps, {})

    state = saga.advance(steps, state, datetime(2026, 12, 3, tzinfo=timezone.utc))

    assert order == ["three", "two", "one"] and state["status"] == saga.COMPENSATED


def test_a_saga_survives_a_restart(service, tmp_path):
    inputs = _inputs("gitops-revert-conflict")
    state = service.start(inputs, "a41f9c2", "sre-demo")

    restarted = GitFixService(service.repository_for, SqliteGitSagaStore(tmp_path / "sagas.db"), service.roles, service.safety)

    assert restarted.get(state["id"], inputs)["status"] == saga.WAITING
    assert restarted.approve(state["id"], inputs, "sre-demo", "after the restart")["status"] == saga.COMPLETED


def test_an_unknown_commit_is_not_found(service):
    with pytest.raises(NotFound):
        service.analyse(_inputs("gitops-revert-conflict"), "0000000")


def test_a_field_the_cause_set_and_a_later_commit_changed_again_is_left_to_a_person():
    inputs = _inputs("gitops-revert-conflict")
    later = [revision for revision in inputs.revisions if revision.commit_sha == "f3e8d21"]
    clash = [type(later[0])(**{**later[0].__dict__, "field": MAX_CONNECTIONS, "previous_value": "20", "current_value": "50"})]

    with pytest.raises(PlanError, match="changed again later"):
        plan_field_revert("a41f9c2", [*inputs.revisions, *clash], inputs.changes, "^EMERGENCY-")


def test_the_routes_run_a_git_fix_end_to_end(tmp_path):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from chabagan.adapters.api_git import create_git_router
    from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
    from chabagan.adapters.sqlite_store import SqliteMetricsStore
    from chabagan.core.incidents.errors import CommandRefused

    database = tmp_path / "platform.db"
    metrics, evidence = SqliteMetricsStore(database), SqliteEvidenceStore(database)
    contents = read_advanced(FIXTURES_DIR, VARIANT, "gitops-revert-conflict")
    metrics.replace_dataset(contents)
    evidence.replace_evidence(contents)
    roles, safety = load_roles(shipped_config("roles.yaml")), load_safety_config(shipped_config("safety.yaml"))
    app = FastAPI()
    app.include_router(create_git_router(metrics, evidence, lambda: roles, lambda: safety, tmp_path / "repos", database))
    app.add_exception_handler(CommandRefused, lambda _request, error: JSONResponse({"error": type(error).__name__}, status_code=409))
    client = TestClient(app)
    dataset = contents.dataset.id

    analysis = client.get("/api/git-fix/analysis", params={"dataset": dataset, "commit": "a41f9c2"}).json()
    started = client.post("/api/git-fix/runs", json={"dataset": dataset, "commit": "a41f9c2", "actor": "sre-demo"}).json()
    approved = client.post(f"/api/git-fix/runs/{started['id']}/approve", json={"dataset": dataset, "actor": "sre-demo", "reason": "ok"}).json()

    assert analysis["plain_revert_conflicts"] == [LEDGER] and analysis["plan"]["kept"][0]["change_record"] == "CHG-2207"
    assert started["status"] == saga.WAITING and approved["status"] == saga.COMPLETED
    assert client.get(f"/api/git-fix/runs/{started['id']}", params={"dataset": dataset}).json()["status"] == saga.COMPLETED
