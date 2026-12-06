from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from dbtw.core import copy, gitops
from dbtw.core.dbtrun import CommandTimeoutError, Completed, run_command
from dbtw.core.gitops import (
    ABSENT,
    BranchStart,
    BranchState,
    Change,
    GitError,
    OpenWork,
    Remote,
    Reviewed,
    branch_has_no_work,
    branch_slug,
    branch_state,
    default_branch,
    digest,
    free_branch_name,
    in_head,
    open_work,
    pull_request_summary,
    push_command,
    remote_state,
    rename_branch,
    repo_root,
    require_work_branch,
    start_branch,
    team_branch_prefix,
    write_reviewed,
    your_turn,
)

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


def test_branch_state_in_a_sub_folder_gives_paths_from_that_folder(tmp_path: Path) -> None:
    """Issue #72: a dbt project in a sub-folder of the repository. `git status
    --porcelain` gives paths from the top, and each other path of the tool is a
    path from the project folder (`ls-tree`, `git add` in that folder)."""
    repo = _repo(tmp_path)
    project = repo / "transform"
    (project / "models").mkdir(parents=True)
    (project / "models" / "new.sql").write_text("select 1\n")
    (repo / "other.txt").write_text("outside\n")
    state = branch_state(project, run_command)
    assert state.changed == ("../other.txt", "models/new.sql")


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
    assert branch_state(repo, run_command).changes == (Change("a.txt", "changed", staged=True),)


def test_a_change_is_staged_only_when_the_work_tree_adds_nothing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for name in ("rm.txt", "gone.txt", "both.txt"):
        (repo / name).write_text("x\n")
    _git(repo, "add", "rm.txt", "gone.txt", "both.txt")
    _git(repo, "commit", "-q", "-m", "more")
    _git(repo, "rm", "-q", "rm.txt")
    (repo / "gone.txt").unlink()
    (repo / "both.txt").write_text("y\n")
    _git(repo, "add", "both.txt")
    (repo / "both.txt").write_text("z\n")
    staged = {c.path: (c.kind, c.staged) for c in branch_state(repo, run_command).changes}
    assert staged == {
        "rm.txt": ("deleted", True),
        "gone.txt": ("deleted", False),
        "both.txt": ("changed", False),
    }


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


def _out(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=ISOLATED
    )
    return done.stdout.strip()


def _cloned(tmp_path: Path, default: str = "main") -> tuple[Path, Path]:
    """A bare origin whose default branch is `default`, and a clone of it."""
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", default, str(origin)],
        check=True,
        capture_output=True,
        env=ISOLATED,
    )
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", default)
    (seed / "a.txt").write_text("one\n")
    _git(seed, "add", "a.txt")
    _git(seed, "commit", "-q", "-m", "first")
    _git(seed, "push", "-q", str(origin), default)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    _git(clone, "remote", "set-head", "origin", "-a")
    return origin, clone


def _snapshot(repo: Path) -> tuple[str, str]:
    return _out(repo, "rev-parse", "HEAD"), _out(repo, "branch", "--list")


def test_start_branch_from_origin_default(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    start = start_branch(clone, "dbtw/add-ads", run_command)
    assert start == BranchStart(
        name="dbtw/add-ads",
        renamed_from=None,
        base="main",
        commands=(
            ("git", "status", "--porcelain", "-z", "-uall"),
            ("git", "fetch", "origin"),
            ("git", "switch", "--no-track", "-c", "dbtw/add-ads", "origin/main"),
        ),
    )
    assert _out(clone, "branch", "--show-current") == "dbtw/add-ads"
    assert _out(clone, "rev-parse", "HEAD") == _out(clone, "rev-parse", "origin/main")


def test_started_branch_has_no_upstream(tmp_path: Path) -> None:
    """A plain push must not go to the default branch: the new branch tracks nothing."""
    _, clone = _cloned(tmp_path)
    start_branch(clone, "dbtw/x", run_command)
    upstream = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "@{u}"],
        cwd=clone, capture_output=True, text=True, env=ISOLATED,
    )  # fmt: skip
    assert upstream.returncode != 0
    assert "no upstream" in upstream.stderr


def test_branches_from_the_remote_default_branch(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path, "develop")
    start = start_branch(clone, "dbtw/x", run_command)
    assert start.base == "develop"
    assert _out(clone, "rev-parse", "HEAD") == _out(clone, "rev-parse", "origin/develop")


def test_branch_starts_from_new_remote_commits(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "b.txt").write_text("b\n")
    _git(other, "add", "b.txt")
    _git(other, "commit", "-q", "-m", "second")
    _git(other, "push", "-q", "origin", "main")
    start_branch(clone, "dbtw/x", run_command)
    assert (clone / "b.txt").read_text() == "b\n"


def test_default_branch_without_origin_head_asks_the_remote(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path, "develop")
    _git(clone, "remote", "set-head", "origin", "-d")
    assert default_branch(clone, run_command) == "develop"


def test_default_branch_of_an_empty_origin_is_refused(tmp_path: Path) -> None:
    empty = tmp_path / "empty.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", str(empty)], check=True, capture_output=True, env=ISOLATED
    )
    repo = _repo(tmp_path)
    _git(repo, "remote", "add", "origin", str(empty))
    with pytest.raises(GitError) as caught:
        default_branch(repo, run_command)
    assert caught.value.key == "git.fail.default_branch"


def test_default_branch_without_origin_head_and_unreachable_remote(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    _git(clone, "remote", "set-head", "origin", "-d")
    origin.rename(tmp_path / "gone.git")
    with pytest.raises(GitError) as caught:
        default_branch(clone, run_command)
    assert caught.value.key == "git.fail.fetch"


def test_dirty_tree_is_refused_and_nothing_switches(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    (clone / "a.txt").write_text("changed\n")
    before = _snapshot(clone)
    with pytest.raises(GitError) as caught:
        start_branch(clone, "dbtw/x", run_command)
    assert caught.value.key == "git.fail.dirty"
    assert str(caught.value) == (
        "Some files have changes that git has not saved: a.txt. "
        "Save the changes in git or ask your team, then try again."
    )
    assert _snapshot(clone) == before


def test_fetch_failure_is_refused(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    before = _snapshot(clone)
    with pytest.raises(GitError) as caught:
        start_branch(clone, "dbtw/x", run_command)
    assert caught.value.key == "git.fail.fetch"
    assert str(caught.value) == (
        "The tool cannot reach your team's git site. Check your network, then try again."
    )
    assert _snapshot(clone) == before


def test_no_origin_is_refused_with_copy_text(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    before = _snapshot(repo)
    with pytest.raises(GitError) as caught:
        start_branch(repo, "dbtw/x", run_command)
    assert caught.value.key == "git.fail.no_origin"
    assert str(caught.value) == (
        "This repository has no remote named origin. Ask your team how they share branches."
    )
    assert _snapshot(repo) == before


def test_used_name_gets_a_number(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    _git(clone, "branch", "dbtw/x")
    assert free_branch_name(clone, "dbtw/x", run_command) == "dbtw/x-2"
    _git(clone, "push", "-q", "origin", "main:dbtw/x-2")
    assert free_branch_name(clone, "dbtw/x", run_command) == "dbtw/x-3"
    assert free_branch_name(clone, "dbtw/y", run_command) == "dbtw/y"


def test_remote_only_name_gets_a_number(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    _git(clone, "push", "-q", "origin", "main:dbtw/x")
    assert free_branch_name(clone, "dbtw/x", run_command) == "dbtw/x-2"


def test_a_remote_name_that_only_ends_with_the_name_does_not_block_it(tmp_path: Path) -> None:
    """`ls-remote` matches ref suffixes: `team/dbtw/x` must not count as `dbtw/x`."""
    _, clone = _cloned(tmp_path)
    _git(clone, "push", "-q", "origin", "main:team/dbtw/x")
    assert free_branch_name(clone, "dbtw/x", run_command) == "dbtw/x"
    _git(clone, "push", "-q", "origin", "main:dbtw/x")
    assert free_branch_name(clone, "dbtw/x", run_command) == "dbtw/x-2"


def test_start_branch_records_the_renamed_name(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    _git(clone, "branch", "dbtw/x")
    start = start_branch(clone, "dbtw/x", run_command)
    assert (start.name, start.renamed_from) == ("dbtw/x-2", "dbtw/x")
    assert _out(clone, "branch", "--show-current") == "dbtw/x-2"


def test_branch_slug() -> None:
    assert branch_slug("add", "Marketing  Ad Spend!") == "dbtw/marketing-ad-spend"
    assert branch_slug("add", "--a & b--") == "dbtw/a-b"
    # Accents fold to their base letter (NFKD), not dropped.
    assert branch_slug("add", "Café déjà") == "dbtw/cafe-deja"
    assert branch_slug("add", "") == "dbtw/add"
    assert branch_slug("add", "!!!") == "dbtw/add"
    long = branch_slug("add", "word " * 20)
    assert long == "dbtw/" + "word-" * 7 + "word"[:4]  # 39 chars, no trailing dash
    cut = branch_slug("add", "a" * 39 + " b")
    assert cut == "dbtw/" + "a" * 39
    assert branch_slug("add", "Add Ads", prefix="feature") == "feature/add-ads"


@pytest.mark.parametrize(
    ("subject", "slug"),
    [
        ("Straße Größe", "dbtw/strasse-grosse"),
        ("STRASSE ẞ", "dbtw/strasse-ss"),
        ("Æble Øl Œuvre", "dbtw/aeble-ol-oeuvre"),
        ("þing Đak Łódź", "dbtw/thing-dak-lodz"),
    ],
)
def test_a_letter_with_no_accent_to_split_off_becomes_its_ascii_letters(
    subject: str, slug: str
) -> None:
    """NFKD gives no ASCII base for ß, æ, ø, œ, þ, đ or ł, so the fold alone
    drops them: "Straße" gave `strae`. Each maps to its usual ASCII spelling."""
    assert branch_slug("add", subject) == slug


@pytest.mark.parametrize(
    ("subject", "slug"),
    [
        ("週次売上", "dbtw/add-weekly-sales"),
        ("ведомость", "dbtw/add-weekly-sales"),
        ("💰", "dbtw/add-weekly-sales"),
        ("", "dbtw/add-weekly-sales"),
        ("Ventes hebdo", "dbtw/ventes-hebdo"),
        ("週次 Sales", "dbtw/sales"),
    ],
)
def test_a_subject_with_no_ascii_letter_names_the_branch_after_the_model(
    subject: str, slug: str
) -> None:
    assert branch_slug("add", subject, model="weekly_sales") == slug


def test_two_subjects_with_no_ascii_letter_give_two_names() -> None:
    first = branch_slug("add", "週次売上", model="weekly_sales")
    second = branch_slug("add", "ведомость", model="ledger")
    assert (first, second) == ("dbtw/add-weekly-sales", "dbtw/add-ledger")


@pytest.mark.parametrize(
    "subject",
    ["週次売上", "ведомость", "💰", "a..b", "x.lock", "@{u}"]
    + ["a b/c\\d", "-x-", "~^:?*[", ".hidden"],
)
@pytest.mark.parametrize("model", ["weekly_sales", ""])
def test_every_branch_slug_is_a_valid_git_branch_name(subject: str, model: str) -> None:
    name = branch_slug("add", subject, model=model)
    done = subprocess.run(["git", "check-ref-format", "--branch", name], capture_output=True)
    assert done.returncode == 0, name
    assert name not in ("dbtw/", "dbtw/-")


def test_branch_has_no_work_until_a_commit_or_a_push(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    start_branch(clone, "dbtw/x", run_command)
    assert branch_has_no_work(clone, "dbtw/x", "main", run_command) is True
    _git(clone, "push", "-q", "origin", "dbtw/x")
    assert branch_has_no_work(clone, "dbtw/x", "main", run_command) is False
    start_branch(clone, "dbtw/y", run_command)
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-q", "-m", "two")
    assert branch_has_no_work(clone, "dbtw/y", "main", run_command) is False


def test_rename_branch_changes_only_the_name(tmp_path: Path) -> None:
    _origin, clone = _cloned(tmp_path)
    start_branch(clone, "dbtw/x", run_command)
    head = _out(clone, "rev-parse", "HEAD")
    moved = rename_branch(clone, "dbtw/x", "dbtw/y", run_command)
    assert (moved.name, moved.renamed_from) == ("dbtw/y", None)
    assert moved.commands[-1] == ("git", "branch", "-m", "dbtw/x", "dbtw/y")
    assert _out(clone, "branch", "--show-current") == "dbtw/y"
    assert _out(clone, "branch", "--list", "dbtw/x") == ""
    assert _out(clone, "rev-parse", "HEAD") == head


def test_rename_branch_takes_the_free_name(tmp_path: Path) -> None:
    _origin, clone = _cloned(tmp_path)
    _git(clone, "branch", "dbtw/y")
    start_branch(clone, "dbtw/x", run_command)
    moved = rename_branch(clone, "dbtw/x", "dbtw/y", run_command)
    assert (moved.name, moved.renamed_from) == ("dbtw/y-2", "dbtw/y")


def test_rename_branch_refuses_a_dirty_tree_and_changes_nothing(tmp_path: Path) -> None:
    _origin, clone = _cloned(tmp_path)
    start_branch(clone, "dbtw/x", run_command)
    (clone / "notes.txt").write_text("mine\n")
    with pytest.raises(GitError) as raised:
        rename_branch(clone, "dbtw/x", "dbtw/y", run_command)
    assert raised.value.key == "git.fail.dirty"
    assert _out(clone, "branch", "--show-current") == "dbtw/x"
    assert (clone / "notes.txt").read_text() == "mine\n"


def test_team_branch_prefix(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    assert team_branch_prefix(clone, run_command) is None
    for name in ("feature/a", "feature/b"):
        _git(clone, "push", "-q", "origin", f"main:{name}")
    _git(clone, "fetch", "-q", "origin")
    # 3 remote branches (main, 2 feature): feature is 2 of 3, more than half
    assert team_branch_prefix(clone, run_command) == "feature"
    _git(clone, "push", "-q", "origin", "main:fix/c")
    _git(clone, "fetch", "-q", "origin")
    assert team_branch_prefix(clone, run_command) is None


def test_team_branch_prefix_needs_three_branches(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    _git(clone, "push", "-q", "origin", "main:feature/a")
    _git(clone, "fetch", "-q", "origin")
    assert team_branch_prefix(clone, run_command) is None


def _recording(seen: list[tuple[str, ...]]):
    def run(args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        seen.append(tuple(args))
        return run_command(args, cwd, timeout)

    return run


def test_start_branch_reads_the_remotes_once_and_before_the_fetch(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    seen: list[tuple[str, ...]] = []
    start_branch(clone, "dbtw/x", _recording(seen))
    assert [args[1] for args in seen] == [
        "status",
        "remote",
        "fetch",
        "symbolic-ref",
        "show-ref",
        "ls-remote",
        "config",
        "switch",
    ]


def test_open_work_on_a_dbtw_branch(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    _git(clone, "switch", "-q", "-c", "dbtw/x")
    (clone / "a.txt").write_text("two\n")
    (clone / "b.sql").write_text("select 1\n")
    assert open_work(clone, run_command) == OpenWork(
        "dbtw/x", (Change("a.txt", "changed"), Change("b.sql", "new"))
    )


def test_no_open_work_when_clean(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    assert open_work(clone, run_command) is None
    _git(clone, "switch", "-q", "-c", "dbtw/x")
    assert open_work(clone, run_command) is None


def test_open_work_never_switches(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    _git(clone, "switch", "-q", "-c", "dbtw/x")
    (clone / "a.txt").write_text("two\n")
    (clone / "b.sql").write_text("select 1\n")
    before = (_snapshot(clone), _out(clone, "status", "--porcelain"))
    seen: list[tuple[str, ...]] = []
    assert open_work(clone, _recording(seen)) is not None
    assert seen
    forbidden = {"switch", "checkout", "stash", "reset", "clean"}
    assert not [args for args in seen if forbidden & set(args)]
    assert (_snapshot(clone), _out(clone, "status", "--porcelain")) == before
    assert (clone / "a.txt").read_text() == "two\n"


def test_changes_on_default_are_open_work(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    (clone / "a.txt").write_text("two\n")
    assert open_work(clone, run_command) == OpenWork("main", (Change("a.txt", "changed"),))


def test_a_clean_default_branch_is_not_open_work(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    assert open_work(clone, run_command) is None


def test_open_work_copy_text() -> None:
    assert copy.text("git.open.add", branch="dbtw/x") == "Add this work to dbtw/x."
    assert copy.text("git.open.commit_first") == (
        "To start a new branch, first save your open work in git. "
        "The tool does not change branches while git has changes that it has not saved."
    )
    assert copy.text("git.open.add_note").startswith("Do this when it is part of the same task")


def _work_branch(tmp_path: Path) -> Path:
    _, clone = _cloned(tmp_path)
    _git(clone, "switch", "-q", "-c", "dbtw/x")
    return clone


def test_digest_of_a_missing_file_is_absent(tmp_path: Path) -> None:
    assert digest(tmp_path / "none.sql") == ABSENT == "absent"


def test_digest_is_sha256_of_the_bytes(tmp_path: Path) -> None:
    (tmp_path / "f").write_bytes(b"abc")
    assert digest(tmp_path / "f") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_writes_a_new_reviewed_file(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("models/staging/s.sql", "select 1\n", ABSENT)
    change = write_reviewed(clone, item, run_command, "main")
    assert change == Change("models/staging/s.sql", "new")
    assert (clone / "models/staging/s.sql").read_text() == "select 1\n"


def test_keeps_the_line_endings_of_the_content(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    write_reviewed(clone, Reviewed("w.sql", "a\r\nb\n", ABSENT), run_command, "main")
    assert (clone / "w.sql").read_bytes() == b"a\r\nb\n"


def test_overwrites_a_reviewed_existing_file(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("a.txt", "two\n", digest(clone / "a.txt"))
    assert write_reviewed(clone, item, run_command, "main") == Change("a.txt", "changed")
    assert (clone / "a.txt").read_text() == "two\n"


def test_content_equal_to_git_returns_none(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("a.txt", "one\n", digest(clone / "a.txt"))
    assert write_reviewed(clone, item, run_command, "main") is None


def test_refused_on_the_default_branch(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    with pytest.raises(GitError) as caught:
        write_reviewed(clone, Reviewed("n.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.on_default"
    assert str(caught.value) == "You are on main. Start a branch first."
    assert not (clone / "n.sql").exists()


def test_a_reviewed_file_edited_by_hand_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("a.txt", "two\n", digest(clone / "a.txt"))
    (clone / "a.txt").write_text("by hand\n")
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, item, run_command, "main")
    assert caught.value.key == "git.fail.changed_after_review"
    assert str(caught.value) == ("a.txt changed after you reviewed it. Review the changes again.")
    assert (clone / "a.txt").read_text() == "by hand\n"


def test_a_reviewed_file_deleted_by_hand_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("a.txt", "two\n", digest(clone / "a.txt"))
    (clone / "a.txt").unlink()
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, item, run_command, "main")
    assert caught.value.key == "git.fail.changed_after_review"
    assert not (clone / "a.txt").exists()


def test_a_new_file_that_appeared_by_hand_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    (clone / "n.sql").write_text("by hand\n")
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("n.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.changed_after_review"
    assert (clone / "n.sql").read_text() == "by hand\n"


def test_a_path_outside_the_project_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    for path in ("../x.sql", str(tmp_path / "abs.sql")):
        with pytest.raises(copy.CopyError) as caught:
            write_reviewed(clone, Reviewed(path, "x\n", ABSENT), run_command, "main")
        assert caught.value.key == "git.fail.outside"
        assert str(caught.value) == (
            f"The tool writes only inside the project. {path} is outside it."
        )
    assert not (tmp_path / "x.sql").exists()
    assert not (tmp_path / "abs.sql").exists()


def test_a_link_that_points_outside_the_project_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (clone / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("link/x.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.outside"
    assert not (outside / "x.sql").exists()


def test_a_deeper_new_folder_is_made(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("models/marts/finance/f.sql", "select 1\n", ABSENT)
    assert write_reviewed(clone, item, run_command, "main") == Change(
        "models/marts/finance/f.sql", "new"
    )
    assert (clone / "models/marts/finance/f.sql").read_text() == "select 1\n"


@pytest.mark.parametrize("form", ["dot", "absolute"])
def test_other_spellings_of_an_inside_path_give_the_change(tmp_path: Path, form: str) -> None:
    clone = _work_branch(tmp_path)
    spelling = {
        "dot": "./a.txt",
        "absolute": str(clone / "a.txt"),
    }[form]
    item = Reviewed(spelling, "two\n", digest(clone / "a.txt"))
    assert write_reviewed(clone, item, run_command, "main") == Change("a.txt", "changed")
    assert (clone / "a.txt").read_text() == "two\n"


def test_a_dotdot_part_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    item = Reviewed("x/../a.txt", "two\n", digest(clone / "a.txt"))
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, item, run_command, "main")
    assert caught.value.key == "git.fail.dotdot"
    assert str(caught.value) == "x/../a.txt has a .. part. Give the path from the project root."
    assert (clone / "a.txt").read_text() == "one\n"


def test_a_dotdot_after_a_link_is_refused(tmp_path: Path) -> None:
    """`resolve()` follows the link before the `..`; the normalized path does not."""
    clone = _work_branch(tmp_path)
    (clone / "real" / "deep").mkdir(parents=True)
    (clone / "a").mkdir()
    (clone / "a" / "link").symlink_to("../real/deep", target_is_directory=True)
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("a/link/../b.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.dotdot"
    assert not (clone / "real" / "b.sql").exists()
    assert not (clone / "a" / "b.sql").exists()


@pytest.mark.parametrize("path", [".git/config", ".git/hooks/pre-commit", ".GIT/config"])
def test_a_path_inside_the_git_folder_is_refused(tmp_path: Path, path: str) -> None:
    clone = _work_branch(tmp_path)
    before = (clone / ".git" / "config").read_bytes()
    item = Reviewed(path, "x\n", digest(clone / path))
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, item, run_command, "main")
    assert caught.value.key == "git.fail.git_folder"
    assert str(caught.value) == "The tool does not write inside the .git folder."
    assert (clone / ".git" / "config").read_bytes() == before
    assert not (clone / ".git" / "hooks" / "pre-commit").exists()


def test_a_file_whose_name_starts_with_dot_git_is_written(tmp_path: Path) -> None:
    """The check is on the whole first part: `.gitignore` is not the .git folder."""
    clone = _work_branch(tmp_path)
    item = Reviewed(".gitignore", "target/\n", ABSENT)
    assert write_reviewed(clone, item, run_command, "main") == Change(".gitignore", "new")


def test_a_folder_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    (clone / "models").mkdir()
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("models", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.not_a_file"
    assert str(caught.value) == (
        "models is a folder or is inside a file. The tool can write only a file."
    )
    assert (clone / "models").is_dir()


def test_a_path_through_a_file_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("a.txt/x.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.not_a_file"
    assert (clone / "a.txt").read_text() == "one\n"


def test_a_link_to_a_file_inside_the_project_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    (clone / "ln.txt").symlink_to("a.txt")
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(
            clone, Reviewed("ln.txt", "two\n", digest(clone / "a.txt")), run_command, "main"
        )
    assert caught.value.key == "git.fail.symlink"
    assert str(caught.value) == (
        "ln.txt is a link to another file. The tool does not write through links."
    )
    assert (clone / "a.txt").read_text() == "one\n"


def test_a_link_to_a_folder_inside_the_project_is_refused(tmp_path: Path) -> None:
    clone = _work_branch(tmp_path)
    (clone / "real").mkdir()
    (clone / "ln").symlink_to("real", target_is_directory=True)
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("ln/x.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.symlink"
    assert caught.value.values["path"] == "ln"
    assert not (clone / "real" / "x.sql").exists()


def test_path_checks_come_before_the_branch_check(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    with pytest.raises(copy.CopyError) as caught:
        write_reviewed(clone, Reviewed("../x.sql", "x\n", ABSENT), run_command, "main")
    assert caught.value.key == "git.fail.outside"


# ---------------------------------------------------------------- your turn

_WORK = BranchState(
    "feat/add-orders",
    (
        Change("models/marts/fct_orders.sql", "new"),
        Change("models/marts/_marts.yml", "changed"),
        Change("models/staging/stg_old.sql", "deleted"),
    ),
)


def test_add_command_lists_exact_paths() -> None:
    """Each changed path, in git status order, deleted files included. Never a folder."""
    turn = your_turn(_WORK, "Add the orders model.")
    assert turn.add == (
        "git add -- models/marts/fct_orders.sql models/marts/_marts.yml models/staging/stg_old.sql"
    )


def test_add_command_leaves_out_a_deletion_that_is_already_staged() -> None:
    """`git add -- <path>` fails for a path that `git rm` already removed."""
    state = BranchState(
        "feat/x",
        (
            Change("old.sql", "deleted", staged=True),
            Change("gone.sql", "deleted"),
            Change("new.sql", "new", staged=True),
        ),
    )
    assert your_turn(state, "m").add == "git add -- gone.sql new.sql"


def test_add_command_is_none_when_only_staged_deletions_are_left() -> None:
    state = BranchState("feat/x", (Change("old.sql", "deleted", staged=True),))
    turn = your_turn(state, "m")
    assert turn.add is None
    assert turn.commit == "git commit -m m"


def test_add_command_quotes_paths_with_spaces() -> None:
    state = BranchState(
        "feat/x",
        (Change("models/my model.sql", "new"), Change("seeds/plain.csv", "changed")),
    )
    assert your_turn(state, "m").add == "git add -- 'models/my model.sql' seeds/plain.csv"


def test_add_command_quotes_a_path_with_a_quote_in_it() -> None:
    state = BranchState("feat/x", (Change("models/team's.sql", "new"),))
    assert your_turn(state, "m").add == "git add -- 'models/team'\"'\"'s.sql'"


def test_your_turn_refuses_no_changes() -> None:
    with pytest.raises(copy.CopyError) as caught:
        your_turn(BranchState("feat/x", ()), "Add the orders model.")
    assert caught.value.key == "git.turn.nothing"
    assert str(caught.value) == "This branch has no changes to commit."


def test_look_commands_only_show_the_changes() -> None:
    assert your_turn(_WORK, "m").look == ("git status -uall", "git diff")


def test_commit_command_quotes_the_message() -> None:
    assert your_turn(_WORK, "Add the orders model.").commit == (
        "git commit -m 'Add the orders model.'"
    )
    assert your_turn(_WORK, "Fix the team's model").commit == (
        "git commit -m 'Fix the team'\"'\"'s model'"
    )


def test_push_command_names_the_branch_and_sets_its_upstream() -> None:
    assert your_turn(_WORK, "m").push == "git push -u origin feat/add-orders"
    assert push_command("feat/odd name") == "git push -u origin 'feat/odd name'"


def test_push_command_needs_no_uncommitted_changes() -> None:
    """After the commit, the tree is clean, and the push page still shows the push."""
    assert push_command("feat/add-orders") == "git push -u origin feat/add-orders"


def test_pull_request_summary_joins_the_lines_in_order() -> None:
    lines = ("Adds fct_orders.", "Checked: the build passed.")
    assert pull_request_summary(lines) == "Adds fct_orders.\nChecked: the build passed."


def test_pull_request_summary_refuses_no_lines() -> None:
    with pytest.raises(ValueError, match="no lines"):
        pull_request_summary(())


def test_your_turn_commands_run_against_a_real_repository(tmp_path: Path) -> None:
    """The add and commit commands, run by a shell, commit exactly the listed files."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "old.sql").write_text("select 0\n", encoding="utf-8")
    _git(repo, "add", "old.sql")
    _git(repo, "commit", "-q", "-m", "start")
    _git(repo, "switch", "-q", "-c", "feat/x")
    (repo / "models").mkdir()
    (repo / "models" / "my model.sql").write_text("select 1\n", encoding="utf-8")
    (repo / "old.sql").unlink()
    turn = your_turn(branch_state(repo, run_command), "Add the team's model.")
    _shell(repo, turn.add, turn.commit)
    assert branch_state(repo, run_command).changes == ()
    shown = subprocess.run(
        ["git", "log", "-1", "--format=%s", "--name-status"],
        cwd=repo, check=True, capture_output=True, text=True, env=ISOLATED,
    ).stdout.split("\n")  # fmt: skip
    assert shown[0] == "Add the team's model."
    assert sorted(line for line in shown[1:] if line) == ["A\tmodels/my model.sql", "D\told.sql"]


def _shell(repo: Path, *lines: str | None) -> None:
    shell_env = {**ISOLATED, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com"}
    shell_env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for line in lines:
        assert line is not None
        done = subprocess.run(
            line, shell=True, cwd=repo, capture_output=True, text=True, env=shell_env
        )
        assert done.returncode == 0, f"{line}\n{done.stderr}"


def _last_commit(repo: Path) -> list[str]:
    shown = _out(repo, "log", "-1", "--format=", "--name-status")
    return sorted(line for line in shown.split("\n") if line)


@pytest.mark.parametrize("more", [True, False])
def test_your_turn_commands_run_after_a_git_rm(tmp_path: Path, more: bool) -> None:
    """A deletion staged by `git rm` is committed, with and without other changes."""
    repo = _repo(tmp_path)
    (repo / "old.sql").write_text("select 0\n", encoding="utf-8")
    _git(repo, "add", "old.sql")
    _git(repo, "commit", "-q", "-m", "more")
    _git(repo, "switch", "-q", "-c", "feat/x")
    _git(repo, "rm", "-q", "old.sql")
    if more:
        (repo / "new.sql").write_text("select 1\n", encoding="utf-8")
    turn = your_turn(branch_state(repo, run_command), "Remove the old model.")
    _shell(repo, *([turn.add] if more else []), turn.commit)
    assert branch_state(repo, run_command).changes == ()
    expected = ["A\tnew.sql", "D\told.sql"] if more else ["D\told.sql"]
    assert _last_commit(repo) == expected


def test_add_command_ends_the_options_before_the_paths() -> None:
    """A path that starts with a dash is a path, not a git option."""
    state = BranchState("feat/x", (Change("-odd.sql", "new"),))
    assert your_turn(state, "m").add == "git add -- -odd.sql"


def test_require_work_branch_refuses_the_default_branch() -> None:
    with pytest.raises(GitError) as caught:
        require_work_branch("main", "main")
    assert caught.value.key == "git.fail.on_default"
    assert str(caught.value) == "You are on main. Start a branch first."
    require_work_branch("feat/x", "main")


# ---------------------------------------------------------------- remote_state, in_head


def test_remote_state_before_the_first_commit_is_no_commit(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    assert remote_state(repo, "main", run_command) == Remote(None, None, 0)
    assert not Remote(None, None, 0).pushed


def test_remote_state_counts_commits_that_no_remote_has(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    remote = remote_state(repo, "main", run_command)
    assert (remote.pushed_to, remote.unpushed, remote.pushed) == (None, 1, False)
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "-u", "origin", "main")
    remote = remote_state(repo, "main", run_command)
    assert (remote.pushed_to == remote.head, remote.unpushed, remote.pushed) == (True, 0, True)
    (repo / "b.txt").write_text("two\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "second")
    remote = remote_state(repo, "main", run_command)
    assert (remote.unpushed, remote.pushed) == (1, False)


def test_in_head_needs_every_path_in_the_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "b.txt").write_text("two\n")
    assert in_head(repo, ["a.txt"], run_command)
    assert not in_head(repo, ["a.txt", "b.txt"], run_command)
    assert not in_head(repo, [], run_command)


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("logs/dbt.log", "/logs/"),
        ("transform/logs/dbt.log", "/transform/logs/"),
        ("transform/target/run/a.sql", "/transform/target/"),
        ("dbt_packages/dbt_utils/macros/a.sql", "/dbt_packages/"),
        (".user.yml", "/.user.yml"),
        ("transform/.user.yml", "/transform/.user.yml"),
        ("models/logs.sql", None),
        ("notes.txt", None),
        ("logs", None),
    ],
)
def test_dbt_output_names_the_folder_or_the_file(path: str, line: str | None) -> None:
    assert gitops._dbt_output(path) == line


def test_dbt_output_names_the_target_folder_of_the_project() -> None:
    """Issue #96: a target-path folder that is not called target."""
    assert gitops._dbt_output("transform/docs/perf_info.json", "transform/docs/") == (
        "/transform/docs/"
    )
    assert gitops._dbt_output("transform/models/a.sql", "transform/docs/") is None


def test_dirty_text_names_five_files_and_counts_the_rest(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    for index in range(7):
        (clone / f"f{index}.txt").write_text("x\n")
    with pytest.raises(GitError) as caught:
        start_branch(clone, "dbtw/x", run_command)
    assert caught.value.values["files"] == "f0.txt, f1.txt, f2.txt, f3.txt, f4.txt and 2 more"


def test_files_that_dbt_wrote_are_kept_out_of_git_and_block_nothing(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    (clone / "logs").mkdir()
    (clone / "logs" / "dbt.log").write_text("x\n")
    (clone / ".user.yml").write_text("id: 1\n")
    started = start_branch(clone, "dbtw/x", run_command)
    assert started.name == "dbtw/x"
    exclude = (clone / ".git" / "info" / "exclude").read_text().splitlines()
    assert exclude.count("/logs/") == 1 and exclude.count("/.user.yml") == 1


def test_a_tracked_file_that_dbt_wrote_again_in_the_target_folder_blocks_nothing(
    tmp_path: Path,
) -> None:
    """Issue #96: the team keeps docs/manifest.json in git, with target-path: docs.

    `dbt parse` writes the file again. The branch starts all the same, the
    file has its committed text back, and the guide does not list it as a
    change of the person. A file that the person changed still blocks.
    """
    _, clone = _cloned(tmp_path)
    (clone / "dbt_project.yml").write_text("name: p\ntarget-path: docs\n")
    (clone / "docs").mkdir()
    (clone / "docs" / "manifest.json").write_text("{}\n")
    _git(clone, "add", "dbt_project.yml", "docs/manifest.json")
    _git(clone, "commit", "-q", "-m", "docs")
    _git(clone, "push", "-q", "origin", "main")
    (clone / "docs" / "manifest.json").write_text('{"parsed": true}\n')
    assert branch_state(clone, run_command) == BranchState("main", ())

    (clone / "a.txt").write_text("mine\n")
    with pytest.raises(GitError) as caught:
        start_branch(clone, "dbtw/x", run_command)
    assert caught.value.values["files"] == "a.txt"
    # A failure changes nothing: dbt's file keeps its text.
    assert (clone / "docs" / "manifest.json").read_text() == '{"parsed": true}\n'

    _git(clone, "checkout", "--", "a.txt")
    started = start_branch(clone, "dbtw/x", run_command)
    assert started.name == "dbtw/x"
    assert (clone / "docs" / "manifest.json").read_text() == "{}\n"
