"""Run an outside program, and find dbt, in one place.

Every later step that runs dbt or git takes a `Runner` instead of calling
`subprocess` itself, so a unit test can hand it a fake and never start a
process.

Two rules keep failures honest:

- A non-zero exit code is a result, not an error. `run_command` returns it and
  the caller decides what it means.
- A program that does not exist raises `FileNotFoundError` unchanged. The
  caller knows what to tell the reader; this module does not guess.

Only a timeout raises here, because a stopped process has no result to return.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dbtw.core import copy
from dbtw.core.profiles import looks_like_production

DEFAULT_TIMEOUT = 600.0


@dataclass(frozen=True, slots=True)
class Completed:
    """What a finished command printed and the code it exited with."""

    returncode: int
    stdout: str
    stderr: str


class Runner(Protocol):
    """Anything that runs a command; tests pass a fake with this shape."""

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed: ...


class CommandTimeoutError(copy.CopyError, RuntimeError):
    """The command ran past its time limit and was stopped."""

    def __init__(self, minutes: str) -> None:
        super().__init__("run.fail.timeout", minutes=minutes)


def run_command(args: Sequence[str], cwd: Path, timeout: float) -> Completed:
    """Run `args` in `cwd`, wait at most `timeout` seconds, and capture the output.

    The output is read as UTF-8, and a byte that is not valid UTF-8 becomes
    U+FFFD (`errors="replace"`). dbt output is only shown as text and searched
    for lines, so a program that prints bad bytes cannot stop the page. A git
    file name with such a byte shows U+FFFD in place of the byte.
    """
    try:
        done = subprocess.run(
            list(args),
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        minutes = str(int(timeout // 60))
        raise CommandTimeoutError(minutes) from exc
    return Completed(done.returncode, done.stdout, done.stderr)


def find_dbt(project: Path) -> Path | None:
    """The project's own dbt if it has one, else the dbt on PATH, else None.

    The project's own install is preferred because it matches the adapter the
    project was built with.
    """
    own = project / ".venv" / "bin" / "dbt"
    if own.is_file():
        return own
    found = shutil.which("dbt")
    return Path(found) if found else None


DEFER_COMMANDS = frozenset({"build", "test", "seed", "show"})


@dataclass(frozen=True, slots=True)
class DbtContext:
    """Where dbt is, which project it runs in, and which target and state it uses."""

    dbt: Path
    project: Path
    target: str
    state_dir: Path | None


def dbt_command(ctx: DbtContext, sub: str, *args: str) -> list[str]:
    """The one place that builds a dbt command line.

    A production target is refused for every subcommand. `build`, `test`,
    `seed` and `show` also defer to the production project map in `state_dir`.
    A state folder that the system refuses to read (for example a permission
    error) raises `run.fail.state_unreadable`, not an `OSError`.
    """
    if looks_like_production(ctx.target):
        raise copy.CopyError("setup.fail.production", name=ctx.target)
    command = [str(ctx.dbt), sub, *args, "--target", ctx.target]
    if sub in DEFER_COMMANDS:
        state = ctx.state_dir
        if state is None:
            raise copy.CopyError("setup.fail.no_state")
        try:
            exists = state.exists()
            has_manifest = exists and (state / "manifest.json").is_file()
        except OSError as exc:
            raise copy.CopyError("run.fail.state_unreadable", folder=str(state)) from exc
        if not exists:
            raise copy.CopyError("run.fail.state_gone", folder=str(state))
        if not has_manifest:  # also covers a path that is a file
            raise copy.CopyError("setup.fail.no_state")
        command += ["--defer", "--state", str(state)]
    return command


def run_dbt(
    ctx: DbtContext, sub: str, *args: str, run: Runner, timeout: float = DEFAULT_TIMEOUT
) -> Completed:
    """Build the command with `dbt_command` and run it in the project folder."""
    return run(dbt_command(ctx, sub, *args), ctx.project, timeout)
