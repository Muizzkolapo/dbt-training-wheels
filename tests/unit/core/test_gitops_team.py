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
    LOOK_COMMANDS,
    GitError,
    commits_ahead,
    files_at,
    local_default_branch,
    origin_url,
    pull_request_link,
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


def test_origin_url_reads_the_remote_and_none_without_origin(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert origin_url(repo, run_command) is None
    _git(repo, "remote", "add", "origin", "git@github.com:acme/shop.git")
    assert origin_url(repo, run_command) == "git@github.com:acme/shop.git"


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
