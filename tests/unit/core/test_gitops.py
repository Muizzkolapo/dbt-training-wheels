from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from dbtw.core import copy
from dbtw.core.dbtrun import CommandTimeoutError, Completed, run_command
from dbtw.core.gitops import BranchState, Change, GitError, branch_state, repo_root

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
# The user's own git settings must not change what these tests see.
ISOLATED = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True, env=ISOLATED)


def _init(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "switch", "-q", "-c", "main")
    return repo


def _repo(tmp_path: Path) -> Path:
    repo = _init(tmp_path)
    (repo / "a.txt").write_text("one\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "first")
    return repo


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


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


def test_change_kinds_from_porcelain(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "gone.txt").write_text("bye\n")
    (repo / "move.txt").write_text("move me\n")
    _git(repo, "add", "gone.txt", "move.txt")
    _git(repo, "commit", "-q", "-m", "more")
    (repo / "new.txt").write_text("new\n")
    (repo / "a.txt").write_text("two\n")
    (repo / "gone.txt").unlink()
    _git(repo, "mv", "move.txt", "moved.txt")
    state = branch_state(repo, run_command)
    assert {c.path: c.kind for c in state.changes} == {
        "new.txt": "new",
        "a.txt": "changed",
        "gone.txt": "deleted",
        "moved.txt": "new",
    }
    assert state.changed == tuple(c.path for c in state.changes)


def test_change_kinds_of_staged_and_mixed_states(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "staged.txt").write_text("s\n")
    _git(repo, "add", "staged.txt")
    (repo / "a.txt").write_text("two\n")
    _git(repo, "add", "a.txt")
    (repo / "a.txt").unlink()
    (repo / "temp.txt").write_text("t\n")
    _git(repo, "add", "temp.txt")
    (repo / "temp.txt").unlink()
    kinds = {c.path: c.kind for c in branch_state(repo, run_command).changes}
    assert kinds == {"staged.txt": "new", "a.txt": "deleted", "temp.txt": "deleted"}


def test_change_kind_of_a_staged_edit_is_changed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("two\n")
    _git(repo, "add", "a.txt")
    assert branch_state(repo, run_command).changes == (Change("a.txt", "changed"),)


def test_branch_state_keeps_new_name_of_a_rename(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "mv", "a.txt", "c.txt")
    (repo / "d.txt").write_text("x\n")
    assert branch_state(repo, run_command).changed == ("c.txt", "d.txt")


def test_branch_state_unquoted_path_with_a_space(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "a b.sql").write_text("select 1\n")
    assert branch_state(repo, run_command).changed == ("a b.sql",)


def test_branch_state_lists_files_inside_a_new_folder(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "models").mkdir()
    (repo / "models" / "x.sql").write_text("select 1\n")
    assert branch_state(repo, run_command).changed == ("models/x.sql",)


def test_branch_state_on_a_branch_with_no_commits(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    (repo / "a.txt").write_text("one\n")
    assert branch_state(repo, run_command) == BranchState("main", (Change("a.txt", "new"),))


def test_branch_state_detached_head_raises(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "--detach")
    with pytest.raises(RuntimeError) as caught:
        branch_state(repo, run_command)
    assert str(caught.value) == copy.text("git.fail.detached")


def _fake(results: dict[str, Completed]):
    def run(args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        return results[args[1]]

    return run


def test_branch_state_branch_command_failure_raises(tmp_path: Path) -> None:
    run = _fake({"branch": Completed(128, "", "boom")})
    with pytest.raises(RuntimeError) as caught:
        branch_state(tmp_path, run)
    assert str(caught.value) == copy.text("git.fail.branch", detail="boom")
    assert isinstance(caught.value, GitError)
    assert (caught.value.key, dict(caught.value.values)) == ("git.fail.branch", {"detail": "boom"})


def test_branch_state_status_command_failure_raises(tmp_path: Path) -> None:
    run = _fake({"branch": Completed(0, "main\n", ""), "status": Completed(1, "", "bad")})
    with pytest.raises(RuntimeError) as caught:
        branch_state(tmp_path, run)
    assert str(caught.value) == copy.text("git.fail.status", detail="bad")
    assert isinstance(caught.value, GitError)
    assert (caught.value.key, dict(caught.value.values)) == ("git.fail.status", {"detail": "bad"})


def test_repo_root_of_a_repo(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert repo_root(repo, run_command) == repo.resolve()


def test_repo_root_none_outside_repo(tmp_path: Path) -> None:
    assert repo_root(tmp_path, run_command) is None


def _missing(args: Sequence[str], cwd: Path, timeout: float) -> Completed:
    raise FileNotFoundError(2, "No such file or directory", args[0])


def test_branch_state_without_git_raises_the_git_missing_text(tmp_path: Path) -> None:
    with pytest.raises(GitError) as caught:
        branch_state(tmp_path, _missing)
    assert caught.value.key == "setup.fail.git_missing"
    assert str(caught.value) == "The tool cannot find git. Install git, then check again."


def test_repo_root_without_git_raises_the_git_missing_text(tmp_path: Path) -> None:
    with pytest.raises(GitError) as caught:
        repo_root(tmp_path, _missing)
    assert caught.value.key == "setup.fail.git_missing"


def _slow(args: Sequence[str], cwd: Path, timeout: float) -> Completed:
    raise CommandTimeoutError(minutes="10")


GIT_TIMEOUT = "git did not finish in 10 minutes. The tool stopped it."


def test_branch_state_git_timeout_raises_the_git_text(tmp_path: Path) -> None:
    with pytest.raises(GitError) as caught:
        branch_state(tmp_path, _slow)
    assert (caught.value.key, dict(caught.value.values)) == (
        "run.fail.timeout.git",
        {"minutes": "10"},
    )
    assert str(caught.value) == GIT_TIMEOUT


def test_repo_root_git_timeout_raises_the_git_text(tmp_path: Path) -> None:
    with pytest.raises(GitError) as caught:
        repo_root(tmp_path, _slow)
    assert caught.value.key == "run.fail.timeout.git"
    assert str(caught.value) == GIT_TIMEOUT
