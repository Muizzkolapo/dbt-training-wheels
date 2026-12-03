"""The git layer, once, against a real repository and a real bare origin.

The unit tests fake or isolate each function. This test runs them in the order
a guide job does: start a branch, write reviewed files, read the state, build
the commands for the person, and run those exact lines through a shell. A shell
is used here and nowhere else, because it proves that a copy-paste works.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from dbtw.core import copy
from dbtw.core.dbtrun import run_command
from dbtw.core.gitops import (
    ABSENT,
    Change,
    Reviewed,
    branch_state,
    default_branch,
    digest,
    open_work,
    start_branch,
    write_reviewed,
    your_turn,
)

ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV
    )
    return done.stdout.strip()


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, Path]:
    """A bare origin whose default is `main`, and a clone of it."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text("project\n")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-q", "-m", "first")
    _git(seed, "push", "-q", str(origin), "main")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    _git(clone, "remote", "set-head", "origin", "-a")
    return origin, clone


def _write(clone: Path, path: str, text: str) -> Change | None:
    item = Reviewed(path, text, digest(clone / path))
    return write_reviewed(clone, item, run_command, "main")


def test_job_from_branch_to_pushed_files(repo: tuple[Path, Path]) -> None:
    origin, clone = repo
    started = start_branch(clone, "dbtw/add-ads", run_command)
    assert (started.name, started.base) == ("dbtw/add-ads", "main")

    assert _write(clone, "models/ads.sql", "select 1\n") == Change("models/ads.sql", "new")
    assert _write(clone, "models/ads.yml", "version: 2\n") == Change("models/ads.yml", "new")

    state = branch_state(clone, run_command)
    assert state.branch == "dbtw/add-ads"
    assert state.changes == (Change("models/ads.sql", "new"), Change("models/ads.yml", "new"))

    turn = your_turn(state, "Add the ads model")
    assert turn.add == "git add -- models/ads.sql models/ads.yml"
    for line in (turn.add, turn.commit, turn.push):
        done = subprocess.run(line, shell=True, cwd=clone, env=ENV, capture_output=True, text=True)
        assert done.returncode == 0, f"{line}\n{done.stderr}"

    assert branch_state(clone, run_command).changes == ()
    assert _git(clone, "rev-parse", "--abbrev-ref", "@{u}") == "origin/dbtw/add-ads"
    assert _git(origin, "branch", "--list", "dbtw/add-ads").strip("* ") == "dbtw/add-ads"
    files = _git(origin, "ls-tree", "-r", "--name-only", "dbtw/add-ads").splitlines()
    assert files == ["README.md", "models/ads.sql", "models/ads.yml"]
    assert _git(origin, "show", "dbtw/add-ads:models/ads.sql") == "select 1"


def test_hand_edit_between_review_and_write_is_refused(repo: tuple[Path, Path]) -> None:
    _, clone = repo
    start_branch(clone, "dbtw/edit", run_command)
    target = clone / "notes.txt"
    target.write_text("reviewed\n")
    seen = digest(target)
    target.write_text("hand edit\n")
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("notes.txt", "new text\n", seen), run_command, "main")
    assert caught.value.key == "git.fail.changed_after_review"
    assert target.read_text() == "hand edit\n"


def test_file_created_after_review_is_refused(repo: tuple[Path, Path]) -> None:
    _, clone = repo
    start_branch(clone, "dbtw/late", run_command)
    target = clone / "late.txt"
    target.write_text("appeared\n")
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("late.txt", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.changed_after_review"
    assert target.read_text() == "appeared\n"


def test_second_job_finds_open_work_and_stays_on_its_branch(repo: tuple[Path, Path]) -> None:
    _, clone = repo
    start_branch(clone, "dbtw/first", run_command)
    _write(clone, "first.sql", "select 1\n")

    work = open_work(clone, run_command)
    assert work is not None
    assert work.branch == "dbtw/first"
    assert work.branch != default_branch(clone, run_command)
    assert work.changes == (Change("first.sql", "new"),)

    with pytest.raises(copy.CopyError) as caught:
        start_branch(clone, "dbtw/second", run_command)
    assert caught.value.key == "git.fail.dirty"
    assert branch_state(clone, run_command).branch == "dbtw/first"
    assert (clone / "first.sql").read_text() == "select 1\n"
