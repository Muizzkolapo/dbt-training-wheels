"""Read where a git checkout stands: its root, its branch, its edited paths.

All git access goes through a `Runner`, so tests can fake it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtrun import DEFAULT_TIMEOUT, CommandTimeoutError, Completed, Runner


class GitError(copy.CopyError, RuntimeError):
    """Git could not answer. The message is copy text, kept with its key and values."""


@dataclass(frozen=True, slots=True)
class BranchState:
    """The current branch and every path with uncommitted changes."""

    branch: str
    changed: tuple[str, ...]


def run_git(args: Sequence[str], cwd: Path, run: Runner) -> Completed:
    """Run `git args` in `cwd`.

    A git that is not installed, or that cannot run, raises `GitError` with the
    text `setup.fail.git_missing`. A git that runs past the time limit raises
    `GitError` with the text `run.fail.timeout.git`: the reader must not read
    that dbt stopped.
    """
    try:
        return run(["git", *args], cwd, DEFAULT_TIMEOUT)
    except (FileNotFoundError, PermissionError) as exc:
        raise GitError("setup.fail.git_missing") from exc
    except CommandTimeoutError as exc:
        raise GitError("run.fail.timeout.git", minutes=exc.values["minutes"]) from exc


def repo_root(cwd: Path, run: Runner) -> Path | None:
    """The top folder of the repository holding `cwd`, or None outside one."""
    done = run_git(["rev-parse", "--show-toplevel"], cwd, run)
    if done.returncode != 0:
        return None
    return Path(done.stdout.strip())


def branch_state(root: Path, run: Runner) -> BranchState:
    """The branch name and the changed paths, in `git status` order.

    `git branch --show-current` also works before the first commit. It prints
    nothing on a detached HEAD, and that is an error: a caller must never take
    a detached HEAD for a branch.

    The status is read with `-z` so that git does not quote odd file names, and
    with `-uall` so that a new folder lists each file in it. A record is a
    two-letter status, a space, then the path. A rename or copy is followed by
    one more field, the old path; it is skipped, and the new path is kept
    because that is the file on disk.
    """
    head = run_git(["branch", "--show-current"], root, run)
    if head.returncode != 0:
        raise GitError("git.fail.branch", detail=head.stderr.strip())
    branch = head.stdout.strip()
    if not branch:
        raise GitError("git.fail.detached")
    status = run_git(["status", "--porcelain", "-z", "-uall"], root, run)
    if status.returncode != 0:
        raise GitError("git.fail.status", detail=status.stderr.strip())
    changed: list[str] = []
    fields = iter(status.stdout.split("\0"))
    for record in fields:
        if not record:
            continue
        changed.append(record[3:])
        if record[0] in "RC" or record[1] in "RC":
            next(fields, None)
    return BranchState(branch, tuple(changed))
