"""A local Git repository standing in for infra/mesh (statement R11). Implements the GitRepository port.

Its history is rebuilt from the dataset's change history: one manifest file per
object, one line per field, one commit per change, with the original author,
time and message. A pull request is a branch; merging is a real `git merge`.
Nothing leaves this machine.
"""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Sequence

from chabagan.core.git_remediation.revert_plan import RevertPlan
from chabagan.core.model import ConfigRevision

MAIN = "main"
PLATFORM = ("cha-bagan-ops", "ops@cha-bagan-ops.local")
COMMITS_FILE, PULLS_FILE, HISTORY_FILE = "chabagan-commits.json", "chabagan-pulls.json", "chabagan-history"


class LocalGitRepository:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    # ---- the history ----

    def prepare(self, revisions: Sequence[ConfigRevision]) -> None:
        fingerprint = _fingerprint(revisions)
        if (self.folder / ".git" / HISTORY_FILE).exists() and (self.folder / ".git" / HISTORY_FILE).read_text() == fingerprint:
            return
        if self.folder.exists():
            shutil.rmtree(self.folder, onerror=_writable)
        self.folder.mkdir(parents=True)
        self._git("init", "-q", "-b", MAIN)
        self._commit_baseline(revisions)
        commits = {}
        for sha, group in _by_commit(revisions):
            self._write_fields(group[0].path, {item.field: item.current_value for item in group})
            first = group[0]
            commits[sha] = self._commit(f"{first.message}\n\nFixture-Commit: {sha}", _person(first.author), first.committed_at.isoformat())
        self._save(COMMITS_FILE, commits)
        self._save(PULLS_FILE, {})
        (self.folder / ".git" / HISTORY_FILE).write_text(fingerprint)

    def plain_revert_conflicts(self, commit: str) -> list[str]:
        """Try `git revert` of the commit on a scratch branch; return the files it conflicts on."""
        local = self._load(COMMITS_FILE)[commit]
        self._git("checkout", "-q", "-b", "scratch-plain-revert", MAIN)
        try:
            result = self._git("revert", "--no-edit", local, check=False, person=PLATFORM)
            if result.returncode == 0:
                return []
            conflicts = self._git("diff", "--name-only", "--diff-filter=U").stdout.split()
            self._git("revert", "--abort", check=False)
            return conflicts
        finally:
            self._git("checkout", "-q", "-f", MAIN)
            self._git("branch", "-q", "-D", "scratch-plain-revert")

    # ---- pull requests ----

    def open_pull_request(self, plan: RevertPlan, title: str) -> dict:
        pulls = self._load(PULLS_FILE)
        number = len(pulls) + 1
        branch = f"fix/{plan.cause_commit}-{number}"
        self._git("checkout", "-q", "-b", branch, MAIN)
        self._write_fields(plan.path, {edit.field: edit.restore_value for edit in plan.edits})
        head = self._commit(f"{title}\n\nUndoes: {plan.cause_commit}", PLATFORM)
        self._git("checkout", "-q", MAIN)
        pull_request = {"number": number, "branch": branch, "head": head, "title": title, "merged": False}
        pulls[str(number)] = pull_request
        self._save(PULLS_FILE, pulls)
        return pull_request

    def run_checks(self, pull_request: dict, plan: RevertPlan) -> list[dict]:
        """CI: the manifest still parses, only the planned fields change, they hold the old values, later changes stay."""
        before, after = self.values(plan.path, MAIN), self.values(plan.path, pull_request["branch"])
        changed = {key for key in after if after[key] != before.get(key)}
        planned = {edit.field for edit in plan.edits}
        kept_wrong = [item.commit for item in plan.kept if after.get(item.field) != item.value]
        return [
            _check("manifest parses", bool(after), f"{len(after)} fields read from {plan.path}"),
            _check("field-level change only", changed <= planned, f"changed: {sorted(changed)}"),
            _check("restores the old values", all(after.get(edit.field) == edit.restore_value for edit in plan.edits),
                   ", ".join(f"{edit.field} = {after.get(edit.field)}" for edit in plan.edits)),
            _check("later changes kept", not kept_wrong,
                   "kept: " + (", ".join(f"{item.commit}{' (EMERGENCY ' + (item.change_record or '') + ')' if item.emergency else ''}" for item in plan.kept) or "none")
                   if not kept_wrong else f"would undo {kept_wrong}"),
        ]

    def merge(self, pull_request: dict, approved_by: str) -> str:
        message = f"Merge pull request #{pull_request['number']}: {pull_request['title']}\n\nApproved-by: {approved_by}"
        self._git("merge", "-q", "--no-ff", pull_request["branch"], "-m", message, person=PLATFORM)
        self._update_pull(pull_request["number"], merged=True)
        return self._head()

    def revert_merge(self, merge_commit: str, reason: str) -> str:
        self._git("revert", "--no-edit", "-m", "1", merge_commit, person=PLATFORM)
        return self._head()

    def close_pull_request(self, pull_request: dict) -> None:
        if not self._load(PULLS_FILE)[str(pull_request["number"])]["merged"]:
            self._git("branch", "-q", "-D", pull_request["branch"], check=False)
        self._update_pull(pull_request["number"], closed=True)

    def values(self, path: str, ref: str = MAIN) -> dict[str, str]:
        shown = self._git("show", f"{ref}:{path}", check=False)
        return _parse(shown.stdout) if shown.returncode == 0 else {}

    def log(self) -> list[str]:
        return self._git("log", "--format=%h %an: %s", MAIN).stdout.splitlines()

    # ---- helpers ----

    def _commit_baseline(self, revisions: Sequence[ConfigRevision]) -> None:
        first_seen: dict[str, dict[str, str]] = {}
        for item in sorted(revisions, key=lambda revision: revision.committed_at):
            first_seen.setdefault(item.path, {}).setdefault(item.field, item.previous_value)
        for path, fields in first_seen.items():
            self._write_fields(path, fields)
        earliest = min(item.committed_at for item in revisions)
        self._commit("Baseline: the values before the first recorded change", ("baseline", "baseline@cha-bagan-ops.local"),
                     earliest.isoformat())

    def _write_fields(self, path: str, updates: dict[str, str]) -> None:
        file = self.folder / path
        fields = _parse(file.read_text(encoding="utf-8")) if file.exists() else {}
        fields.update(updates)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("".join(f"{key}: {value}\n" for key, value in fields.items()), encoding="utf-8", newline="\n")

    def _commit(self, message: str, person: tuple[str, str], at: str | None = None) -> str:
        self._git("add", "-A")
        self._git("commit", "-q", "--allow-empty", "-m", message, person=person, at=at)
        return self._head()

    def _head(self) -> str:
        return self._git("rev-parse", "--short", "HEAD").stdout.strip()

    def _update_pull(self, number: int, **changes) -> None:
        pulls = self._load(PULLS_FILE)
        pulls[str(number)].update(changes)
        self._save(PULLS_FILE, pulls)

    def _load(self, name: str) -> dict:
        return json.loads((self.folder / ".git" / name).read_text(encoding="utf-8"))

    def _save(self, name: str, data: dict) -> None:
        (self.folder / ".git" / name).write_text(json.dumps(data), encoding="utf-8")

    def _git(self, *args: str, check: bool = True, person: tuple[str, str] | None = None, at: str | None = None):
        name, email = person or PLATFORM
        env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
               "GIT_COMMITTER_EMAIL": email, "GIT_TERMINAL_PROMPT": "0"}
        if at:
            env.update(GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at)
        command = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args]
        result = subprocess.run(command, cwd=self.folder, env=env, capture_output=True, text=True)
        if check and result.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result


def _by_commit(revisions: Sequence[ConfigRevision]) -> list[tuple[str, list[ConfigRevision]]]:
    groups: dict[str, list[ConfigRevision]] = {}
    for item in sorted(revisions, key=lambda revision: revision.committed_at):
        groups.setdefault(item.commit_sha, []).append(item)
    return list(groups.items())


def _person(author: str) -> tuple[str, str]:
    """'farhana.akter@kolapata.example' or 'Name <email>' as (name, email)."""
    if "<" in author:
        name, _, email = author.partition("<")
        return name.strip() or "unknown", email.rstrip(">").strip()
    return author.split("@")[0] or "unknown", author if "@" in author else f"{author}@unknown"


def _parse(text: str) -> dict[str, str]:
    return {key.strip(): value.strip() for key, _, value in (line.partition(":") for line in text.splitlines() if ":" in line)}


def _check(name: str, passed: bool, detail: str) -> dict:
    return {"name": name, "passed": passed, "detail": detail}


def _fingerprint(revisions: Sequence[ConfigRevision]) -> str:
    rows = sorted((item.commit_sha, item.path, item.field, item.previous_value, item.current_value, item.committed_at.isoformat())
                  for item in revisions)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _writable(function, path, _info) -> None:
    """Git marks its object files read-only; Windows needs them writable before they can be removed."""
    os.chmod(path, 0o700)
    function(path)
