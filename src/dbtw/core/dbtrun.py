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
    """Run `args` in `cwd`, wait at most `timeout` seconds, and capture the output."""
    try:
        done = subprocess.run(
            list(args),
            cwd=cwd,
            capture_output=True,
            text=True,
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
