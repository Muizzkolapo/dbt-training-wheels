"""What the your-turn pages show: the commands that the person runs.

The tool never commits or pushes. At the end of a writing job these pages show
the exact commands, read from git at each page load. A command is project data
(`<pre data-project="command">`); the one line under it that says what it does
is copy.

A page that cannot show its commands shows why, in copy: a git error, no
changes to commit, no commit message from the job, or the default branch. It
never fails with a server error. Each such text names only terms that its page
declares: the look page declares none, so it has its own term-free texts.

The review page reads three things from git and changes nothing: the current
branch, the default branch and the push URL of `origin` (a push goes there,
persona round 3). From them it shows the link that opens a new pull request on
a git site that the tool knows (`gitops.pull_request_link`), or the steps in
plain words, and how the person sees that the pull request is open. When the
fetch URL of origin is not its push URL, the push and review pages say where
the push goes (`Where`). The commit page reads the name and the email that git
writes in the commit (`gitops.commit_author`), and sets nothing. The tool never
opens the browser and never calls the API of a git site. The dashboards page does
not call git: it reads the production project map, to name where the team
keeps the tables and views of the folder of each end model of the work, and
gives the files and the git commands of a change after the pull request
(`change_commands`). The review page of the add job keeps what the person
says of the pull request (`guide_add.review_data`); `read_progress` reads
the push that the answer needs.

The branch page of a writing job has one action, "Start the branch"
(`start_work_branch`). Before the action it shows the checks and the exact
commands (`branch_plan`, spec 6.4.1); after it, the commands that ran. When the
current branch is a branch of the tool with files not committed, it offers to
add the work to that branch in place of a new one (spec 6.4.3).

After a new paste the person can still be on the branch that the tool started
for the last paste (`prior`). When that branch has nothing on it (no commit
that the main branch lacks, not pushed, a clean tree), the action does not
start a second branch and leave the first one empty. It gives the first branch
the name of the new work (`git branch -m`), or keeps it when the name is the
same. Spec 6.4.2: the name comes from the job and its subject. Spec 1.5 and
3.3: the tool commits, pushes and deletes nothing, and loses no work.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from dbtw.core import copy
from dbtw.core.dbtrun import DbtContext, Runner, dbt_command, find_dbt
from dbtw.core.gitops import (
    CONFIG_COMMANDS,
    LOOK_COMMANDS,
    PUSH_AGAIN,
    Author,
    BranchState,
    GitError,
    OpenWork,
    Origin,
    PullRequestLink,
    Remote,
    add_command,
    asks_password,
    branch_has_no_work,
    branch_slug,
    branch_state,
    commit_author,
    commit_command,
    current_branch,
    default_branch,
    free_branch_name,
    in_head,
    open_work,
    origin_urls,
    pull_request_link,
    pull_request_summary,
    push_command,
    remote_state,
    rename_branch,
    rename_commands,
    require_work_branch,
    shown_remote,
    start_branch,
    start_commands,
    start_point,
    team_branch_prefix,
    your_turn,
)
from dbtw.core.setup import read_state_dir

_LOOK_LINES = ("page.turn.look.status", "page.turn.look.diff")


@dataclass(frozen=True, slots=True)
class TurnText:
    """The words that a writing job gives its your-turn pages.

    `message` is the commit message. `summary` is the lines of the pull request
    summary. `change_message` is the commit message of a change after the pull
    request (the dashboards page). Each is STE text that the job made.
    """

    message: str
    summary: tuple[str, ...]
    change_message: str


@dataclass
class DefaultBranch:
    """The default branch of the team, read once from origin when a page needs it.

    A read that fails raises its `GitError` and caches nothing, so the next page
    load tries again.
    """

    name: str | None = None

    def get(self, project: Path, run: Runner) -> str:
        if self.name is None:
            self.name = default_branch(project, run)
        return self.name


@dataclass(frozen=True, slots=True)
class Said:
    """A copy key and its values, shown in place of the commands."""

    key: str
    values: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Command:
    """One command block: the command line and the copy key of its one line."""

    line: str
    explains: str


def turn_data(
    key: str, project: Path, run: Runner, text: TurnText | None, default: DefaultBranch
) -> dict[str, object]:
    """The template values of the your-turn page `key`.

    `problem` is a `Said` when the page cannot show its commands, else None.
    `author` (commit page): the `Author` that git writes in the commit, and
    `config` the two `git config` commands when git lacks a name or an email.
    `where` (push page): a `Where` when the push URL is not the fetch URL.
    `plan` is None: the branch page of a job without a branch action shows
    only the current branch (a writing job gives a `BranchPlan`).
    """
    data: dict[str, object] = {
        "problem": None,
        "commands": (),
        "summary": None,
        "plan": None,
        "author": None,
        "config": (),
        "where": None,
        # The review page of a job that keeps the answer "I opened the pull
        # request" sets it to True or False (`guide_add.review_data`).
        "opened": None,
    }
    if key == "review":
        if text is None:
            data["problem"] = Said("page.turn.review.no_text")
        else:
            data["summary"] = pull_request_summary(text.summary)
            data.update(_where_to_ask(project, run, default))
        return data
    if key == "dashboards":
        return data
    try:
        state = branch_state(project, run)
        if key == "look":
            data.update(_look(state))
        else:
            data.update(
                _for_page(
                    key,
                    state,
                    text,
                    lambda: default.get(project, run),
                    lambda: commit_author(project, run),
                    lambda: origin_urls(project, run),
                )
            )
    except GitError as exc:
        # The look page declares no term, and a git error text can name one.
        data["problem"] = (
            Said("page.turn.look.git_error") if key == "look" else Said(exc.key, dict(exc.values))
        )
    except copy.CopyError as exc:
        data["problem"] = Said(exc.key, dict(exc.values))
    return data


@dataclass(frozen=True, slots=True)
class Where:
    """The fetch URL and the push URL of origin when they differ, as a page shows them."""

    fetch: str
    push: str


@dataclass(frozen=True, slots=True)
class AskFor:
    """Where and how the person opens the pull request (persona round 2, R1).

    `branch` goes into `default`. `link` says where, from the push URL of
    origin: a git site with its `url`, a git site that the tool does not
    know, or a folder. `state` is the word that the git site shows for an
    open pull request (persona round 3, T4). `where` is set when the fetch
    URL is not the push URL.
    """

    branch: str
    default: str
    link: PullRequestLink
    state: str = "Open"
    where: Where | None = None


# Azure DevOps shows an open pull request as "Active". The other sites, and
# the steps for a site that the tool does not know, say "Open".
_OPEN_STATE = {"azure": "Active"}


def _where(origin: Origin) -> Where | None:
    if not origin.differ:
        return None
    return Where(shown_remote(origin.fetch), shown_remote(origin.push))


def _where_to_ask(project: Path, run: Runner, default: DefaultBranch) -> dict[str, object]:
    """`ask`: an `AskFor`, or `ask_problem`: the git text that stops the page from reading git."""
    try:
        branch = current_branch(project, run)
        base = default.get(project, run)
        origin = origin_urls(project, run)
    except GitError as exc:
        return {"ask": None, "ask_problem": Said(exc.key, dict(exc.values))}
    if origin is None:
        # `default.get` read origin, and `origin` was removed after it.
        return {"ask": None, "ask_problem": Said("git.fail.no_origin")}
    link = pull_request_link(origin.push, branch, base)
    state = _OPEN_STATE.get(link.site, "Open")
    return {"ask": AskFor(branch, base, link, state, _where(origin)), "ask_problem": None}


@dataclass(frozen=True, slots=True)
class EndTable:
    """One end model of the work: the table or the view that a dashboard can read.

    `name` is the model name, `folder` the folder of its file, and `kind`
    the object that dbt makes for it: "table" or "view" (persona round 5, V3).
    """

    name: str
    folder: str
    kind: Literal["table", "view"]


@dataclass(frozen=True, slots=True)
class Place:
    """Where the end table `table` goes in production.

    `relation` is `<database>.<schema>` when every model and seed of the
    folder of `table` in the production project map is in that one schema,
    else None.
    """

    table: EndTable
    relation: str | None


def production_places(project: Path, ends: Sequence[EndTable]) -> tuple[Place, ...]:
    """One `Place` for each end table of the work (persona rounds 2 and 5, R15 and V3).

    The new table is not in the production project map yet, so the place is
    the schema of the other tables of its folder there. The setup check (row
    7) reads the map before any job page opens. A map that cannot be read
    here gives no place: the dashboards page then names no schema, and the
    next setup check says why.
    """
    if not ends:
        return ()
    state_dir = read_state_dir(project)
    if state_dir is None:
        return ()
    try:
        nodes = json.loads((state_dir / "manifest.json").read_text(encoding="utf-8"))["nodes"]
    except (OSError, ValueError, KeyError, TypeError):
        return ()
    schemas: dict[str, set[str]] = {}
    for raw in nodes.values():
        if raw.get("resource_type") not in ("model", "seed"):
            continue
        folder = PurePosixPath(raw["original_file_path"]).parent.as_posix()
        relation = ".".join(part for part in (raw.get("database"), raw.get("schema")) if part)
        schemas.setdefault(folder, set()).add(relation)
    places: list[Place] = []
    for end in ends:
        found = schemas.get(end.folder, set())
        places.append(Place(end, next(iter(found)) if len(found) == 1 else None))
    return tuple(places)


@dataclass(frozen=True, slots=True)
class TurnProgress:
    """The your-turn steps that git shows done, for the files that the job wrote.

    `committed`: each written file is in the commit at HEAD, and git shows no
    change to it. `pushed`: committed, and the branch of the same name on origin is at
    HEAD. A job that wrote no file (or a git that failed) has neither.
    """

    committed: bool = False
    pushed: bool = False


def turn_progress(
    branch: BranchState | None, remote: Remote | None, found: bool, paths: Sequence[str]
) -> TurnProgress:
    """The `TurnProgress` of `paths` from what git showed.

    `found` is True when each path is in the commit at HEAD (`gitops.in_head`).
    """
    if branch is None or remote is None or not found:
        return TurnProgress()
    committed = not set(paths) & set(branch.changed)
    return TurnProgress(committed=committed, pushed=committed and remote.pushed)


def read_progress(project: Path, run: Runner, paths: Sequence[str]) -> TurnProgress:
    """The `TurnProgress` of `paths`, read from git now. A git that fails raises `GitError`."""
    branch = branch_state(project, run)
    remote = remote_state(project, branch.branch, run)
    found = remote.head is not None and in_head(project, paths, run)
    return turn_progress(branch, remote, found, paths)


def change_commands(paths: Sequence[str], text: TurnText | None) -> dict[str, object]:
    """The files and the git commands of a change after the pull request (persona round 6, X1).

    `change_files`: the files of the job, which the person may change.
    `change_commit`: `git add --` with each of them and `git commit -m` with
    the change message, built as the commit page builds its commands. A file
    that did not change adds nothing, so the one add command fits any change.
    `change_push`: the plain push. The push page pushed with `-u`, so git
    knows where the branch goes. A job with no written file, or no text yet,
    gives no command.
    """
    if not paths or text is None:
        return {"change_files": (), "change_commit": (), "change_push": ()}
    return {
        "change_files": tuple(paths),
        "change_commit": (
            Command(add_command(paths), "page.turn.dashboards.change.add"),
            Command(commit_command(text.change_message), "page.turn.dashboards.change.commit"),
        ),
        "change_push": (Command(PUSH_AGAIN, "page.turn.dashboards.change.push"),),
    }


def rebuild_commands(project: Path, target: str, select: Sequence[str]) -> dict[str, object]:
    """The build command of the dashboards page, for a change after the pull request.

    The build page of the guide builds only the files as the tool wrote them
    (`guide_files.is_written`), so after a change by hand the person types
    the same command that the build page runs (`dbtrun.dbt_command`: the
    development target, deferred to the saved production folder) with the
    program name `dbt` in place of the path of the dbt that the guide runs.
    A job that builds nothing gives no command. `rebuild_problem`: why the
    tool cannot give the command.
    """
    data: dict[str, object] = {"rebuild": (), "rebuild_problem": None}
    if not select:
        return data
    dbt = find_dbt(project)
    if dbt is None:
        data["rebuild_problem"] = Said("setup.fail.dbt_missing")
        return data
    try:
        line = dbt_command(
            DbtContext(dbt, project, target, read_state_dir(project)), "build", "--select", *select
        )
    except copy.CopyError as exc:
        data["rebuild_problem"] = Said(exc.key, dict(exc.values))
        return data
    # The person types the program name, not the path of the dbt that the
    # guide found (persona round 5, V2). The rest is the command of the build
    # page.
    typed = ["dbt", *line[1:]]
    data["rebuild"] = (Command(shlex.join(typed), "page.turn.dashboards.change.build"),)
    return data


def _look(state: BranchState) -> dict[str, object]:
    """`git status`, and `git diff` only when git tracks a changed file.

    `git diff` shows nothing for a new file: git does not track it yet.
    """
    if not state.changes:
        return {"problem": Said("page.turn.look.nothing")}
    tracked = any(change.kind != "new" for change in state.changes)
    commands = tuple(
        Command(c, line)
        for c, line in zip(LOOK_COMMANDS, _LOOK_LINES, strict=True)
        if tracked or c != "git diff"
    )
    return {"commands": commands, "new_files": any(c.kind == "new" for c in state.changes)}


# The two `git config` commands of the commit page, each with its line.
_CONFIG = tuple(
    Command(line, f"page.turn.commit.config.{name}")
    for line, name in zip(CONFIG_COMMANDS, ("name", "email"), strict=True)
)


def _for_page(
    key: str,
    state: BranchState,
    text: TurnText | None,
    default: Callable[[], str],
    read_author: Callable[[], Author],
    read_origin: Callable[[], Origin | None],
) -> dict[str, object]:
    if key == "branch":
        return {"branch_name": state.branch}
    if key == "commit":
        require_work_branch(state.branch, default())
        if text is None:
            raise copy.CopyError("turn.no_text")
        turn = your_turn(state, text.message)
        commit = Command(turn.commit, "page.turn.commit.commit")
        author = read_author()
        config = () if author.known else _CONFIG
        if turn.add is None:
            return {"commands": (commit,), "author": author, "config": config}
        commands = (Command(turn.add, "page.turn.commit.add"), commit)
        return {"commands": commands, "author": author, "config": config}
    if key == "push":
        require_work_branch(state.branch, default())
        origin = read_origin()
        password = origin is not None and asks_password(origin.push)
        return {
            "commands": (Command(push_command(state.branch), "page.turn.push.push"),),
            "where": None if origin is None else _where(origin),
            # Persona round 5, V7: a password hint only for an https push URL.
            "fail": "page.turn.push.fail" if password else "page.turn.push.fail.key",
        }
    # A page in YOUR_TURN_PAGES or BRANCH_PAGE with no branch here is a code
    # mistake; the route tests open every one of them.
    raise LookupError(f"the your-turn page {key} has no data")


# ---------------------------------------------------------------- the branch page


@dataclass(frozen=True, slots=True)
class StartedBranch:
    """The branch that a writing job works on, after the branch page's action.

    `renamed_from` is the wanted name when it was in use. `commands` are the
    command lines that ran; empty when the work was added to the open branch
    or to the empty branch of the last paste. `moved_from` is the old name of
    the empty branch that the action gave this name.
    """

    name: str
    renamed_from: str | None
    commands: tuple[str, ...]
    moved_from: str | None = None


@dataclass(frozen=True, slots=True)
class BranchPlan:
    """What the branch page of a writing job shows.

    One of four states. `started`: the action is done. `open_branch`: the
    current branch of the tool has files not committed, and the page offers
    to add the work to it. `empty_branch`: the person is on the empty branch
    that the tool started for the last paste; the action gives it the name
    `name` (with `commands`), or keeps it when `name` is the same. Else the
    page shows the branch that the action starts (`name`, from `base`) and the
    commands it runs. `problem` is a git error that stops the page from
    reading git; the action then shows it again.
    """

    started: StartedBranch | None = None
    open_branch: str | None = None
    empty_branch: str | None = None
    name: str | None = None
    base: str | None = None
    commands: tuple[str, ...] = ()
    problem: Said | None = None

    @property
    def start(self) -> str | None:
        """The start point of the switch command (`gitops.start_point`), or None with no base."""
        return None if self.base is None else start_point(self.base)


def _lines(commands: tuple[tuple[str, ...], ...]) -> tuple[str, ...]:
    return tuple(shlex.join(command) for command in commands)


def _open_on_tool_branch(project: Path, run: Runner) -> tuple[str | None, OpenWork | None]:
    """The team prefix, and the open work when it is on a branch with that prefix.

    The prefix is the one that the tool gives its branch names (`dbtw` when
    the team has none). Open work on any other branch is not offered.
    """
    prefix = team_branch_prefix(project, run)
    work = open_work(project, run)
    if work is not None and work.branch.startswith(f"{prefix or 'dbtw'}/"):
        return prefix, work
    return prefix, None


def _on_empty_prior(project: Path, run: Runner, prior: str | None, base: str) -> bool:
    """True when the current branch is `prior` and nothing is on it (`branch_has_no_work`)."""
    if prior is None or current_branch(project, run) != prior:
        return False
    return branch_has_no_work(project, prior, base, run)


def branch_plan(
    project: Path,
    run: Runner,
    job: str,
    subject: str,
    started: StartedBranch | None,
    default: DefaultBranch,
    model: str = "",
    prior: str | None = None,
) -> BranchPlan:
    """What the branch page shows for the job `job` with the subject `subject`.

    `model` is the first model of the work: the branch name uses it when the
    subject gives no name (`branch_slug`). `prior` is the branch that the tool
    started for an earlier paste of this person, or None.
    """
    if started is not None:
        return BranchPlan(started=started)
    try:
        prefix, work = _open_on_tool_branch(project, run)
        if work is not None:
            return BranchPlan(open_branch=work.branch)
        wanted = branch_slug(job, subject, prefix, model)
        base = default.get(project, run)
        if prior is not None and _on_empty_prior(project, run, prior, base):
            if wanted == prior:
                return BranchPlan(empty_branch=prior, name=prior, base=base)
            name = free_branch_name(project, wanted, run)
            moves = _lines(rename_commands(prior, name))
            return BranchPlan(empty_branch=prior, name=name, base=base, commands=moves)
        name = free_branch_name(project, wanted, run)
    except GitError as exc:
        return BranchPlan(problem=Said(exc.key, dict(exc.values)))
    return BranchPlan(name=name, base=base, commands=_lines(start_commands(name, base)))


def start_work_branch(
    project: Path,
    run: Runner,
    job: str,
    subject: str,
    default: DefaultBranch,
    model: str = "",
    prior: str | None = None,
) -> StartedBranch:
    """The action of the branch page: keep the open branch of the tool, or start one.

    When the person is on `prior` and nothing is on it, the action gives it
    the new name, or keeps it when the name is the same: no empty branch
    stays behind. `start_branch` refuses a tree that is not clean, a fetch that fails and a
    switch that fails, with a `GitError`; nothing changes then. The tool never
    switches or stashes while files are not committed (spec 6.4.3).
    """
    prefix, work = _open_on_tool_branch(project, run)
    if work is not None:
        return StartedBranch(work.branch, None, ())
    wanted = branch_slug(job, subject, prefix, model)
    if prior is not None and _on_empty_prior(project, run, prior, default.get(project, run)):
        if wanted == prior:
            return StartedBranch(prior, None, ())
        moved = rename_branch(project, prior, wanted, run)
        return StartedBranch(moved.name, moved.renamed_from, _lines(moved.commands), prior)
    started = start_branch(project, wanted, run)
    default.name = started.base
    return StartedBranch(started.name, started.renamed_from, _lines(started.commands))
