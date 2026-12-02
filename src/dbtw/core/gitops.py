"""Read where a git checkout stands: its root, its branch, its edited paths.

All git access goes through a `Runner`, so tests can fake it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dbtw.core.dbtrun import DEFAULT_TIMEOUT, Runner

_RENAME_ARROW = " -> "


@dataclass(frozen=True, slots=True)
class BranchState:
    """The current branch and every path with uncommitted changes."""

    branch: str
    changed: tuple[str, ...]


def repo_root(cwd: Path, run: Runner) -> Path | None:
    """The top folder of the repository holding `cwd`, or None outside one."""
    done = run(["git", "rev-parse", "--show-toplevel"], cwd, DEFAULT_TIMEOUT)
    if done.returncode != 0:
        return None
    return Path(done.stdout.strip())


def branch_state(root: Path, run: Runner) -> BranchState:
    """The branch name and the changed paths, in `git status --porcelain` order.

    Each porcelain line is a two-letter status, a space, then the path. For a
    rename ("old -> new") the new path is kept, since that is the file on disk.
    """
    head = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], root, DEFAULT_TIMEOUT)
    if head.returncode != 0:
        raise RuntimeError(f"git could not read the branch: {head.stderr.strip()}")
    status = run(["git", "status", "--porcelain"], root, DEFAULT_TIMEOUT)
    if status.returncode != 0:
        raise RuntimeError(f"git could not read the status: {status.stderr.strip()}")
    changed = tuple(
        line[3:].split(_RENAME_ARROW)[-1] for line in status.stdout.splitlines() if line
    )
    return BranchState(head.stdout.strip(), changed)
