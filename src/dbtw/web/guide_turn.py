"""What the your-turn pages show: the commands that the person runs.

The tool never commits or pushes. At the end of a writing job these pages show
the exact commands, read from git at each page load. A command is project data
(`<pre data-project="command">`); the one line under it that says what it does
is copy.

A page that cannot show its commands shows why, in copy: a git error, no
changes to commit, no commit message from the job, or the default branch. It
never fails with a server error. Each such text names only terms that its page
declares: the look page declares none, so it has its own term-free texts.

The review and dashboards pages do not call git.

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

import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtrun import Runner
from dbtw.core.gitops import (
    LOOK_COMMANDS,
    BranchState,
    GitError,
    OpenWork,
    branch_has_no_work,
    branch_slug,
    branch_state,
    current_branch,
    default_branch,
    free_branch_name,
    open_work,
    pull_request_summary,
    push_command,
    rename_branch,
    rename_commands,
    require_work_branch,
    start_branch,
    start_commands,
    team_branch_prefix,
    your_turn,
)

_LOOK_LINES = ("page.turn.look.status", "page.turn.look.diff")


@dataclass(frozen=True, slots=True)
class TurnText:
    """The words that a writing job gives its your-turn pages.

    `message` is the commit message. `summary` is the lines of the pull request
    summary. Both are STE text that the job made.
    """

    message: str
    summary: tuple[str, ...]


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
    `plan` is None: the branch page of a job without a branch action shows
    only the current branch (a writing job gives a `BranchPlan`).
    """
    data: dict[str, object] = {"problem": None, "commands": (), "summary": None, "plan": None}
    if key == "review":
        if text is None:
            data["problem"] = Said("page.turn.review.no_text")
        else:
            data["summary"] = pull_request_summary(text.summary)
        return data
    if key == "dashboards":
        return data
    try:
        state = branch_state(project, run)
        if key == "look":
            data.update(_look(state))
        else:
            data.update(_for_page(key, state, text, lambda: default.get(project, run)))
    except GitError as exc:
        # The look page declares no term, and a git error text can name one.
        data["problem"] = (
            Said("page.turn.look.git_error") if key == "look" else Said(exc.key, dict(exc.values))
        )
    except copy.CopyError as exc:
        data["problem"] = Said(exc.key, dict(exc.values))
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


def _for_page(
    key: str, state: BranchState, text: TurnText | None, default: Callable[[], str]
) -> dict[str, object]:
    if key == "branch":
        return {"branch_name": state.branch}
    if key == "commit":
        require_work_branch(state.branch, default())
        if text is None:
            raise copy.CopyError("turn.no_text")
        turn = your_turn(state, text.message)
        commit = Command(turn.commit, "page.turn.commit.commit")
        if turn.add is None:
            return {"commands": (commit,)}
        return {"commands": (Command(turn.add, "page.turn.commit.add"), commit)}
    if key == "push":
        require_work_branch(state.branch, default())
        return {"commands": (Command(push_command(state.branch), "page.turn.push.push"),)}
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
