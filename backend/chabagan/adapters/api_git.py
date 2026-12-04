"""HTTP routes for the Git remediation (statement R11). An APIRouter; the main app includes it.

    GET  /api/git-fix/analysis?dataset=&commit=   the field-level plan, the plain-revert conflict, sync and revert timing
    POST /api/git-fix/runs                        start the Saga: safety chain, then a pull request waiting for approval
    POST /api/git-fix/runs/{id}/approve           a named person approves (autonomy L1); CI, merge and sync follow
    POST /api/git-fix/runs/{id}/resume            run the waiting steps again (for example once a sync window closes)
    POST /api/git-fix/runs/{id}/fail              the fix did not hold: every step is undone, newest first
    GET  /api/git-fix/runs/{id}?dataset=          the Saga's steps
"""
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Callable

from fastapi import APIRouter
from pydantic import BaseModel

from chabagan.adapters.git_saga_store import SqliteGitSagaStore
from chabagan.adapters.local_git import LocalGitRepository
from chabagan.core.git_remediation.git_fix import FixInputs, GitFixService
from chabagan.core.git_remediation.sync_windows import parse_windows
from chabagan.core.incidents.errors import NotFound
from chabagan.core.planning.safety_config import SafetyConfig
from chabagan.core.roles import Roles


class StartBody(BaseModel):
    dataset: str
    commit: str
    actor: str


class DecisionBody(BaseModel):
    dataset: str
    actor: str
    reason: str | None = None


class ResumeBody(BaseModel):
    dataset: str
    at: datetime | None = None  # a demo may move the clock forward, for example past a sync window


def create_git_router(
    metrics, evidence, roles: Callable[[], Roles], safety: Callable[[], SafetyConfig], repositories: Path, database: Path
) -> APIRouter:
    """metrics and evidence are the platform's stores; repositories is where the local Git repositories live."""
    service = GitFixService(
        repository_for=lambda dataset_id: LocalGitRepository(Path(repositories) / dataset_id.replace("/", "_")),
        store=SqliteGitSagaStore(database),
        roles=roles,
        safety=safety,
    )
    router = APIRouter()

    def inputs(dataset_id: str) -> FixInputs:
        dataset = metrics.get_dataset(dataset_id)
        if dataset is None:
            raise NotFound("dataset", dataset_id, "List the stored datasets with GET /api/datasets.")
        return FixInputs(
            dataset_id=dataset.id,
            now=dataset.window_end,
            revisions=evidence.config_revisions(dataset.id),
            changes=evidence.change_records(dataset.id),
            controllers=evidence.controllers(dataset.id),
            windows=parse_windows(metrics.dataset_context(dataset.id).get("sync_windows") or []),
            logs=evidence.log_lines(dataset.id),
            metrics=metrics.metric_series(dataset.id),
        )

    @router.get("/api/git-fix/analysis")
    def analysis(dataset: str, commit: str):
        found = service.analyse(inputs(dataset), commit)
        return {
            "plan": asdict(found["plan"]),
            "plain_revert_conflicts": found["plain_revert_conflicts"],
            "sync": found["sync"],
            "direct_fix": [
                {**asdict(item), "by": item.by.isoformat() if item.by else None} for item in found["direct_fix"]
            ],
            "gate": found["gate"],
        }

    @router.post("/api/git-fix/runs")
    def start(body: StartBody):
        return service.start(inputs(body.dataset), body.commit, body.actor)

    @router.post("/api/git-fix/runs/{saga_id}/approve")
    def approve(saga_id: str, body: DecisionBody):
        return service.approve(saga_id, inputs(body.dataset), body.actor, body.reason)

    @router.post("/api/git-fix/runs/{saga_id}/resume")
    def resume(saga_id: str, body: ResumeBody):
        return service.resume(saga_id, inputs(body.dataset), body.at)

    @router.post("/api/git-fix/runs/{saga_id}/fail")
    def fail(saga_id: str, body: DecisionBody):
        return service.report_failure(saga_id, inputs(body.dataset), body.actor, body.reason)

    @router.get("/api/git-fix/runs/{saga_id}")
    def get(saga_id: str, dataset: str):
        return service.get(saga_id, inputs(dataset))

    return router
