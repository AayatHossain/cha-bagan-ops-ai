"""What the Git remediation needs from the outside: a Git repository and a place to keep Saga state."""
from typing import Protocol, Sequence

from chabagan.core.git_remediation.revert_plan import RevertPlan
from chabagan.core.model import ConfigRevision


class GitRepository(Protocol):
    """The repository the GitOps controller applies (infra/mesh). Today a local stand-in."""

    def prepare(self, revisions: Sequence[ConfigRevision]) -> None:
        """Make sure the repository holds this change history, oldest first."""
        ...

    def plain_revert_conflicts(self, commit: str) -> list[str]:
        """Try a plain `git revert` of the commit on a scratch branch: the files it conflicts on, or none."""
        ...

    def open_pull_request(self, plan: RevertPlan, title: str) -> dict:
        """A branch with only the plan's field edits, as a pull request: {"number", "branch", "head"}."""
        ...

    def run_checks(self, pull_request: dict, plan: RevertPlan) -> list[dict]:
        """CI on the pull request: [{"name", "passed", "detail"}]."""
        ...

    def merge(self, pull_request: dict, approved_by: str) -> str: ...

    def revert_merge(self, merge_commit: str, reason: str) -> str: ...

    def close_pull_request(self, pull_request: dict) -> None: ...

    def values(self, path: str, ref: str = "main") -> dict[str, str]:
        """The fields a manifest holds on a branch."""
        ...


class SagaStore(Protocol):
    def new_id(self) -> str: ...

    def save(self, dataset_id: str, state: dict) -> None: ...

    def load(self, saga_id: str) -> tuple[str, dict] | None:
        """(dataset id, state), or None when no such Saga exists."""
        ...
