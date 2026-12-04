"""Step 27: a port switched to its second adapter by config only runs the same incident (statement Section 19)."""
from pathlib import Path

import pytest

from chabagan.adapters.gitops_cluster import GIT, GitOpsCluster
from chabagan.adapters.live_telemetry import LiveTelemetry
from chabagan.adapters.local_git import LocalGitRepository
from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_evidence import SqliteEvidenceStore
from chabagan.adapters.yaml_config import load_slo_config
from chabagan.core.incidents.lifecycle import Status
from chabagan.core.planning.ladder import ROLL_BACK
from chabagan.core.remediation.service import ActionRequest, RemediationService
from chabagan.settings import PROJECT_ROOT, Settings, shipped_config
from chabagan.wiring import build_platform

from fakes import FixedClock
from incident_setup import SRE, WALL_START, incident_service, plan_action, planned

CONFIG = load_slo_config(shipped_config("slo.yaml"))


def _remediation(kind: str, incidents, database: Path) -> RemediationService:
    cluster = SimulatedCluster(database)
    port = cluster if kind == "simulated" else GitOpsCluster(cluster, database.parent / "git", SqliteEvidenceStore(database).config_revisions)
    return RemediationService(incidents, cluster=port, aftermath=cluster, outbox=SqliteAuditStore(database))


@pytest.mark.parametrize("kind", ["simulated", "git"])
def test_the_same_rollback_recovers_through_either_remediation_adapter(kind, fresh_database):
    incidents = incident_service(fresh_database, CONFIG, clock=FixedClock(WALL_START))
    remediation = _remediation(kind, incidents, fresh_database)
    incident = planned(incidents, "A")
    action = plan_action(incident, ROLL_BACK)
    incidents.decide_action(incident.id, SRE, "approve", action["id"], "checked")

    remediation.request_action(incident.id, ActionRequest(SRE, incident.plan["id"], action["id"], f"swap-{kind}"))
    remediation.run_pending()

    after = incidents.incident(incident.id)
    assert after.status is Status.VERIFYING and after.recovery_verified
    if kind == "git":
        changes = remediation.cluster.changes
        assert {change.route for change in changes} == {GIT} and all(change.merge_commit for change in changes)
        merged = LocalGitRepository(fresh_database.parent / "git" / "corrected_A").log()
        assert any("Merge pull request" in line for line in merged)


def _settings(tmp_path: Path, telemetry: str, remediation: str) -> Settings:
    (tmp_path / "telemetry.yaml").write_text(
        shipped_config("telemetry.yaml").read_text(encoding="utf-8").replace("source: fixtures", f"source: {telemetry}"), encoding="utf-8")
    (tmp_path / "remediation.yaml").write_text(f"adapter: {remediation}\n", encoding="utf-8")
    return Settings(database_path=tmp_path / "swap.db", slo_config_path=shipped_config("slo.yaml"), fixtures_dir=PROJECT_ROOT / "fixtures",
                    telemetry_config_path=tmp_path / "telemetry.yaml", remediation_config_path=tmp_path / "remediation.yaml")


def test_the_adapters_are_chosen_by_config_alone(tmp_path):
    stored = build_platform(_settings(tmp_path, "fixtures", "simulated"))
    live = build_platform(_settings(tmp_path, "live", "git"))

    assert stored.live is None and isinstance(stored.remediation.cluster, SimulatedCluster)
    assert isinstance(live.incidents.telemetry.metrics, LiveTelemetry) and isinstance(live.remediation.cluster, GitOpsCluster)
