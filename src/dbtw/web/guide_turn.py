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
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtrun import Runner
from dbtw.core.gitops import (
    LOOK_COMMANDS,
    BranchState,
    GitError,
    branch_state,
    default_branch,
    pull_request_summary,
    push_command,
    require_work_branch,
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
    """
    data: dict[str, object] = {"problem": None, "commands": (), "summary": None}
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
    if not state.changes:
        return {"problem": Said("page.turn.look.nothing")}
    commands = tuple(Command(c, line) for c, line in zip(LOOK_COMMANDS, _LOOK_LINES, strict=True))
    return {"commands": commands}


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
