"""What the your-turn pages show: the commands that the person runs.

The tool never commits or pushes. At the end of a writing job these pages show
the exact commands, read from git at each page load. A command is project data
(`<pre data-project="command">`); the one line under it that says what it does
is copy.

A page that cannot show its commands shows why, in copy: a git error, no
changes to commit (`git.turn.nothing`), or no commit message from the job
(`turn.no_text`). It never fails with a server error.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtrun import Runner
from dbtw.core.gitops import (
    LOOK_COMMANDS,
    BranchState,
    branch_state,
    pull_request_summary,
    push_command,
    require_changes,
    your_turn,
)


@dataclass(frozen=True, slots=True)
class TurnText:
    """The words that a writing job gives its your-turn pages.

    `message` is the commit message. `summary` is the lines of the pull request
    summary. Both are STE text that the job made.
    """

    message: str
    summary: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Said:
    """A copy key and its values, shown in place of the commands."""

    key: str
    values: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Command:
    """One command block: the command lines and the copy key of its one line."""

    line: str
    explains: str


def turn_data(key: str, project: Path, run: Runner, text: TurnText | None) -> dict[str, object]:
    """The template values of the your-turn page `key`.

    `problem` is a `Said` when the page cannot show its commands, else None.
    """
    data: dict[str, object] = {"problem": None, "commands": (), "summary": None}
    try:
        state = branch_state(project, run)
        data.update(_for_page(key, state, text))
    except copy.CopyError as exc:
        # GitError is a CopyError: a git failure and a refusal both show as copy.
        data["problem"] = Said(exc.key, dict(exc.values))
    return data


def _for_page(key: str, state: BranchState, text: TurnText | None) -> dict[str, object]:
    if key == "branch":
        return {"branch_name": state.branch}
    if key == "look":
        require_changes(state)
        return {"commands": (Command("\n".join(LOOK_COMMANDS), "page.turn.look.explain"),)}
    if key == "commit":
        turn = your_turn(state, _text(text).message)
        return {
            "commands": (
                Command(turn.add, "page.turn.commit.add"),
                Command(turn.commit, "page.turn.commit.commit"),
            )
        }
    if key == "push":
        return {"commands": (Command(push_command(state.branch), "page.turn.push.push"),)}
    if key == "review":
        return {"summary": pull_request_summary(_text(text).summary)}
    if key == "dashboards":
        return {}
    # A page in YOUR_TURN_PAGES or BRANCH_PAGE with no branch here is a code
    # mistake; the route tests open every one of them.
    raise LookupError(f"the your-turn page {key} has no data")


def _text(text: TurnText | None) -> TurnText:
    if text is None:
        raise copy.CopyError("turn.no_text")
    return text
