from __future__ import annotations

import subprocess
from pathlib import Path

from dbtw.core.dbtrun import run_command
from dbtw.core.gitops import BranchState, branch_state, repo_root

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "switch", "-q", "-c", "main")
    (repo / "a.txt").write_text("one\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "first")
    return repo


def test_branch_state_clean(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert branch_state(repo, run_command) == BranchState("main", ())


def test_branch_state_lists_changed_paths(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("two\n")
    (repo / "b.txt").write_text("new\n")
    state = branch_state(repo, run_command)
    assert state.branch == "main"
    assert state.changed == ("a.txt", "b.txt")


def test_branch_state_keeps_new_name_of_a_rename(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "mv", "a.txt", "c.txt")
    assert branch_state(repo, run_command).changed == ("c.txt",)


def test_repo_root_of_a_repo(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert repo_root(repo, run_command) == repo.resolve()


def test_repo_root_none_outside_repo(tmp_path: Path) -> None:
    assert repo_root(tmp_path, run_command) is None
