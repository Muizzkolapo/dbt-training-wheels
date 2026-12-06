"""The read-only git queries of the last pages and the frame (persona round 2).

R1: the link that opens a new pull request on the git site of the team, from
the URL of `origin`. R2 and R8: the files of the team's default branch, and
how far the current branch is from it. Each query only reads.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from tests.unit.core.test_gitops import _cloned, _git, _out, _repo

from dbtw.core.dbtrun import run_command
from dbtw.core.gitops import (
    CONFIG_COMMANDS,
    LOOK_COMMANDS,
    Author,
    GitError,
    Origin,
    commit_author,
    commits_ahead,
    fetches_every_branch,
    files_at,
    local_default_branch,
    origin_urls,
    pull_request_link,
    remote_is_folder,
    remote_state,
    shown_remote,
    start_branch,
    team_ref,
)

BRANCH = "dbtw/segment-totals"


# ---------------------------------------------------------------- R1: the link


@pytest.mark.parametrize(
    "remote",
    [
        "git@github.com:acme/shop.git",
        "https://github.com/acme/shop.git",
        "https://github.com/acme/shop",
        "ssh://git@github.com/acme/shop.git",
        "ssh://git@ssh.github.com:443/acme/shop.git",
        "https://x-token:secret@github.com/acme/shop.git",
    ],
)
def test_github_link_compares_the_branch_with_the_default(remote: str) -> None:
    link = pull_request_link(remote, BRANCH, "main")
    assert (link.kind, link.site) == ("site", "github")
    assert link.host == "github.com"
    assert link.url == ("https://github.com/acme/shop/compare/main...dbtw/segment-totals?expand=1")
    # A token in the remote URL never shows on the page.
    assert "secret" not in (link.url or "")


@pytest.mark.parametrize(
    ("remote", "base"),
    [
        ("git@gitlab.com:acme/data/shop.git", "https://gitlab.com/acme/data/shop"),
        ("https://gitlab.com/acme/data/shop.git", "https://gitlab.com/acme/data/shop"),
        ("git@gitlab.example.org:team/shop.git", "https://gitlab.example.org/team/shop"),
        ("ssh://git@code.gitlab.example.org:2222/team/shop.git", "https://code.gitlab.example.org/team/shop"),
    ],
)  # fmt: skip
def test_gitlab_link_opens_a_new_merge_request(remote: str, base: str) -> None:
    link = pull_request_link(remote, BRANCH, "develop")
    assert (link.kind, link.site) == ("site", "gitlab")
    assert link.url == (
        f"{base}/-/merge_requests/new"
        "?merge_request%5Bsource_branch%5D=dbtw%2Fsegment-totals"
        "&merge_request%5Btarget_branch%5D=develop"
    )


@pytest.mark.parametrize(
    "remote",
    ["git@bitbucket.org:acme/shop.git", "https://dana@bitbucket.org/acme/shop.git"],
)
def test_bitbucket_link_names_source_and_destination(remote: str) -> None:
    link = pull_request_link(remote, BRANCH, "main")
    assert (link.kind, link.site) == ("site", "bitbucket")
    assert link.url == (
        "https://bitbucket.org/acme/shop/pull-requests/new?source=dbtw%2Fsegment-totals&dest=main"
    )


@pytest.mark.parametrize(
    ("remote", "base"),
    [
        ("https://dev.azure.com/acme/Data/_git/shop", "https://dev.azure.com/acme/Data/_git/shop"),
        ("https://acme@dev.azure.com/acme/Data/_git/shop", "https://dev.azure.com/acme/Data/_git/shop"),
        ("git@ssh.dev.azure.com:v3/acme/Data/shop", "https://dev.azure.com/acme/Data/_git/shop"),
        ("https://acme.visualstudio.com/Data/_git/shop", "https://acme.visualstudio.com/Data/_git/shop"),
        ("acme@vs-ssh.visualstudio.com:v3/acme/Data/shop", "https://acme.visualstudio.com/Data/_git/shop"),
    ],
)  # fmt: skip
def test_azure_link_opens_the_create_page(remote: str, base: str) -> None:
    link = pull_request_link(remote, BRANCH, "main")
    assert (link.kind, link.site) == ("site", "azure")
    assert link.url == f"{base}/pullrequestcreate?sourceRef=dbtw%2Fsegment-totals&targetRef=main"


@pytest.mark.parametrize(
    ("remote", "host"),
    [
        ("git@git.acme.internal:data/shop.git", "git.acme.internal"),
        ("https://user:pw@gitea.acme.com/data/shop.git", "gitea.acme.com"),
        # A known host with a path that is not owner/repo: no link is made up.
        ("https://github.com/acme", "github.com"),
        ("https://dev.azure.com/acme/Data", "dev.azure.com"),
    ],
)
def test_an_unknown_site_gives_no_link_and_names_only_the_host(remote: str, host: str) -> None:
    link = pull_request_link(remote, BRANCH, "main")
    assert (link.kind, link.host, link.url, link.site) == ("unknown", host, None, "")


@pytest.mark.parametrize(
    "remote",
    [
        "/srv/git/shop.git",
        "../origin.git",
        "./origin.git",
        "file:///srv/git/shop.git",
        "C:\\git\\shop",
    ],
)
def test_a_folder_origin_gives_no_link(remote: str) -> None:
    link = pull_request_link(remote, BRANCH, "main")
    assert (link.kind, link.host, link.url) == ("folder", "", None)


def test_origin_urls_read_the_fetch_and_the_push_url(tmp_path: Path) -> None:
    """A push goes to the push URL (persona round 3, cause of Q4): read both."""
    repo = _repo(tmp_path)
    assert origin_urls(repo, run_command) is None
    _git(repo, "remote", "add", "origin", "git@github.com:acme/shop.git")
    same = Origin("git@github.com:acme/shop.git", "git@github.com:acme/shop.git")
    assert origin_urls(repo, run_command) == same
    assert not same.differ
    _git(repo, "remote", "set-url", "--push", "origin", "/srv/git/shop.git")
    split = origin_urls(repo, run_command)
    assert split == Origin("git@github.com:acme/shop.git", "/srv/git/shop.git")
    assert split is not None and split.differ


@pytest.mark.parametrize(
    ("remote", "folder"),
    [
        ("git@github.com:acme/shop.git", False),
        ("https://git.acme.internal/d/s.git", False),
        ("/srv/git/shop.git", True),
        ("../origin.git", True),
        ("file:///srv/git/shop.git", True),
    ],
)
def test_remote_is_folder_reads_only_the_url(remote: str, folder: bool) -> None:
    assert remote_is_folder(remote) is folder


@pytest.mark.parametrize(
    ("remote", "shown"),
    [
        ("git@github.com:acme/shop.git", "github.com/acme/shop.git"),
        ("https://dana:token@git.acme.internal/d/s.git", "git.acme.internal/d/s.git"),
        ("ssh://git@ssh.github.com:443/acme/shop.git", "ssh.github.com/acme/shop.git"),
        ("/srv/git/shop.git", "/srv/git/shop.git"),
    ],
)
def test_shown_remote_never_shows_a_user_name_or_a_token(remote: str, shown: str) -> None:
    assert shown_remote(remote) == shown


def test_pushed_rests_on_the_origin_branch_at_head(tmp_path: Path) -> None:
    """The push of the tool's command updates `refs/remotes/origin/<branch>`.

    A commit that only another remote has is not on origin: not pushed.
    """
    origin, clone = _cloned(tmp_path)
    _git(clone, "switch", "-q", "-c", BRANCH)
    (clone / "x.sql").write_text("select 1\n")
    _git(clone, "add", "x.sql")
    _git(clone, "commit", "-q", "-m", "x")
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True, capture_output=True)
    _git(clone, "remote", "add", "other", str(other))
    _git(clone, "push", "-q", "other", BRANCH)
    remote = remote_state(clone, BRANCH, run_command)
    assert (remote.unpushed, remote.pushed) == (0, False)
    _git(clone, "push", "-q", "-u", "origin", BRANCH)
    remote = remote_state(clone, BRANCH, run_command)
    assert remote.pushed
    assert remote.pushed_to == remote.head
    assert origin.is_dir()


def test_a_push_from_a_single_branch_clone_reads_as_pushed(tmp_path: Path) -> None:
    """Issue #68 (persona test): `git clone --depth 1` reads only the default
    branch. A push from it wrote no `refs/remotes/origin/<branch>`, so the review
    page said "Push it first" after the push, and never opened."""
    origin, full = _cloned(tmp_path)
    clone = tmp_path / "single"
    _git(tmp_path, "clone", "-q", "--single-branch", str(origin), str(clone))
    _git(clone, "remote", "set-head", "origin", "-a")
    assert not fetches_every_branch(clone, run_command)
    assert fetches_every_branch(full, run_command)

    started = start_branch(clone, BRANCH, run_command)
    glob = BRANCH.rpartition("/")[0] + "/*"
    assert started.commands[-1] == ("git", "remote", "set-branches", "--add", "origin", glob)
    (clone / "x.sql").write_text("select 1\n")
    _git(clone, "add", "x.sql")
    _git(clone, "commit", "-q", "-m", "x")
    _git(clone, "push", "-q", "-u", "origin", BRANCH)  # the push line of the guide

    assert remote_state(clone, BRANCH, run_command).pushed


def test_a_fetch_from_a_single_branch_clone_works_before_the_push(tmp_path: Path) -> None:
    """Issue #100. The fetch rule named the work branch, so each `git fetch`
    failed ("couldn't find remote ref") until the branch was pushed. The next
    "Start the branch" then said that the git site cannot be reached."""
    origin, _full = _cloned(tmp_path)
    clone = tmp_path / "single"
    _git(tmp_path, "clone", "-q", "--single-branch", str(origin), str(clone))
    _git(clone, "remote", "set-head", "origin", "-a")
    start_branch(clone, BRANCH, run_command)
    _git(clone, "fetch", "-q", "origin")
    # A second branch of the tool adds no second rule.
    _git(clone, "switch", "-q", "-")
    second = start_branch(clone, BRANCH + "-two", run_command)
    assert not [c for c in second.commands if "set-branches" in c]
    rules = _out(clone, "config", "--get-all", "remote.origin.fetch").splitlines()
    assert len(rules) == 2
    _git(clone, "fetch", "-q", "origin")


def test_a_full_clone_gets_no_extra_command(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    started = start_branch(clone, BRANCH, run_command)
    assert not [c for c in started.commands if "set-branches" in c]
    assert _out(clone, "config", "--get-all", "remote.origin.fetch").count("\n") == 0


def test_commit_author_reads_the_git_settings_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = _repo(tmp_path)
    assert commit_author(repo, run_command) == Author(None, None)
    _git(repo, "config", "user.name", "Dana Lee")
    assert commit_author(repo, run_command) == Author("Dana Lee", None)
    _git(repo, "config", "user.email", "dana@example.com")
    author = commit_author(repo, run_command)
    assert author == Author("Dana Lee", "dana@example.com")
    assert author.known
    assert not Author("Dana Lee", None).known
    assert not Author(None, "dana@example.com").known


def test_the_config_commands_hold_placeholders_and_set_the_global_values() -> None:
    name, email = CONFIG_COMMANDS
    assert name == 'git config --global user.name "Your Name"'
    assert email == 'git config --global user.email "you@example.com"'


# ---------------------------------------------------------------- R2 and R8: the default branch


def test_team_ref_prefers_the_origin_branch_then_the_local_one(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    assert team_ref(clone, "main", run_command) == "refs/remotes/origin/main"
    _git(clone, "update-ref", "-d", "refs/remotes/origin/main")
    assert team_ref(clone, "main", run_command) == "refs/heads/main"
    assert team_ref(clone, "trunk", run_command) is None


def test_local_default_branch_reads_origin_head_without_the_network(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path, "trunk")
    assert local_default_branch(clone, run_command) == "trunk"
    _git(clone, "remote", "set-head", "origin", "-d")
    # The remote is still there, but the tool does not ask it.
    origin.rename(tmp_path / "gone.git")
    assert local_default_branch(clone, run_command) is None


def test_files_at_lists_the_files_of_the_default_branch_only(tmp_path: Path) -> None:
    _, clone = _cloned(tmp_path)
    _git(clone, "switch", "-q", "-c", BRANCH)
    (clone / "models").mkdir()
    (clone / "models" / "new.sql").write_text("select 1\n")
    _git(clone, "add", "models/new.sql")
    _git(clone, "commit", "-q", "-m", "new")
    assert files_at(clone, "refs/remotes/origin/main", run_command) == frozenset({"a.txt"})
    assert files_at(clone, "HEAD", run_command) == frozenset({"a.txt", "models/new.sql"})


def test_files_at_a_ref_that_does_not_resolve_raises(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    with pytest.raises(GitError):
        files_at(repo, "refs/heads/nothing", run_command)


def test_commits_ahead_counts_the_commits_that_the_default_branch_lacks(tmp_path: Path) -> None:
    origin, clone = _cloned(tmp_path)
    _git(clone, "switch", "-q", "-c", BRANCH)
    assert commits_ahead(clone, "refs/remotes/origin/main", run_command) == 0
    for name in ("x.sql", "y.sql"):
        (clone / name).write_text("select 1\n")
        _git(clone, "add", name)
        _git(clone, "commit", "-q", "-m", name)
    assert commits_ahead(clone, "refs/remotes/origin/main", run_command) == 2
    # The team accepts the branch into main; after a fetch git shows it there.
    _git(clone, "push", "-q", "origin", f"{BRANCH}:main")
    _git(clone, "fetch", "-q", "origin")
    assert commits_ahead(clone, "refs/remotes/origin/main", run_command) == 0
    assert _out(clone, "branch", "--show-current") == BRANCH
    assert origin.is_dir()


# ---------------------------------------------------------------- R7: the look command


def test_the_look_page_lists_each_file_of_a_new_folder(tmp_path: Path) -> None:
    """`git status` shows a new folder as one line; `-uall` lists each file in it."""
    repo = _repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "key_is_unique.sql").write_text("select 1\n")
    command = LOOK_COMMANDS[0].split()
    shown = subprocess.run(command, cwd=repo, check=True, capture_output=True, text=True).stdout
    assert "tests/key_is_unique.sql" in shown
