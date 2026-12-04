"""The Remediation port through Git (R11): a change is a pull request, merged, then applied by the GitOps sync.

The second adapter of the Remediation port, chosen by config/remediation.yaml. The action
reaching here was already approved at the safety gate; the pull request records that, CI
checks that only the planned field changes, and the merge goes to main. The GitOps
controller then applies Git's value, modelled as a sync into the simulated cluster, which
is what every later read sees. An object no Git repository holds (a pod label, a traffic
weight set at run time) is changed directly, and the log says so.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from chabagan.adapters.local_git import LocalGitRepository
from chabagan.adapters.simulated_cluster import SimulatedCluster
from chabagan.core.git_remediation.revert_plan import FieldRevert, RevertPlan
from chabagan.core.model import ConfigRevision

GIT, DIRECT = "git", "direct"


class GitCheckFailed(RuntimeError):
    pass


@dataclass(frozen=True)
class GitChange:
    """One change and how it reached the cluster: through a merged pull request, or directly."""

    dataset_id: str
    target: str
    field: str
    value: str
    route: str  # GIT or DIRECT
    pull_request: int | None
    merge_commit: str | None
    at: datetime


class GitOpsCluster:
    def __init__(self, cluster: SimulatedCluster, repositories: Path, revisions: Callable[[str], Sequence[ConfigRevision]]):
        self.cluster, self.repositories, self.revisions = cluster, Path(repositories), revisions
        self.changes: list[GitChange] = []

    def current_value(self, dataset_id: str, target: str, field: str) -> str | None:
        """What runs in the cluster: Git's value once the controller synced it."""
        return self.cluster.current_value(dataset_id, target, field)

    def set_value(self, dataset_id: str, target: str, field: str, value: str) -> None:
        revisions = self.revisions(dataset_id)
        path = next((item.path for item in revisions if f"{item.object_kind}/{item.object_name}" == target), None)
        if path is None:
            self.cluster.set_value(dataset_id, target, field, value)
            self._log(dataset_id, target, field, value, DIRECT, None, None)
            return
        repository = LocalGitRepository(self.repositories / dataset_id.replace("/", "_"))
        repository.prepare(revisions)
        plan = _one_field(target, path, field, repository.values(path).get(field, ""), value, revisions)
        pull_request = repository.open_pull_request(plan, f"Platform action: {target} {field} -> {value}")
        failed = [check for check in repository.run_checks(pull_request, plan) if not check["passed"]]
        if failed:
            repository.close_pull_request(pull_request)
            raise GitCheckFailed(f"CI refused pull request #{pull_request['number']}: {failed[0]['name']} ({failed[0]['detail']})")
        merge = repository.merge(pull_request, approved_by="the person who approved this action at the safety gate")
        self.cluster.set_value(dataset_id, target, field, value)  # the GitOps controller's sync applies the merged value
        self._log(dataset_id, target, field, value, GIT, pull_request["number"], merge)

    def _log(self, dataset_id, target, field, value, route, number, merge) -> None:
        self.changes.append(GitChange(dataset_id, target, field, value, route, number, merge, datetime.now(timezone.utc)))


def _one_field(target: str, path: str, field: str, live: str, value: str, revisions: Sequence[ConfigRevision]) -> RevertPlan:
    repository = next(item.repository for item in revisions if item.path == path)
    return RevertPlan(cause_commit="platform-action", target=target, repository=repository, path=path,
                      edits=(FieldRevert(field, live, value),), kept=(), skipped=(), plain_revert_risk=None)
