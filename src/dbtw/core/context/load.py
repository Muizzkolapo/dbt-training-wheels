"""The one way to get the context of a dbt project: ask dbt.

`load_context` runs the same checks as the setup check, with the same
functions: it finds dbt and refuses dbt Fusion (row 1), needs dbt_project.yml
(row 2), chooses the target (row 3), refuses a production target (row 4) and
runs `dbt parse` through `parse_project` (row 5). The context comes from the
project map that the parse wrote. `dbtw convert`, `dbtw web <sql>` and the old
walk call it, so the guide and these front ends read a project the same way.

Every failure raises `ContextLoadError`, a `copy.CopyError` with the setup
key. The caller shows its text; nothing falls back to reading the files.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from dbtw.core import copy
from dbtw.core.context.from_map import context_from_map
from dbtw.core.context.types import ProjectContext
from dbtw.core.dbtrun import CommandTimeoutError, Runner
from dbtw.core.setup import (
    CheckResult,
    DbtCannotRunError,
    check_dbt,
    check_project_file,
    check_target,
    choose_target,
    load_production,
    parse_project,
)


class ContextLoadError(copy.CopyError):
    """The tool cannot get the context of `project`. The text is the setup text.

    `detail` is the error lines of dbt's output when dbt failed to parse
    the project, else empty. The message names the project folder, then gives
    the setup text and, on the next lines, the detail: `setup.fail.parse` tells
    the reader to read those lines. The folder is named because the setup text
    does not say which project failed.
    """

    def __init__(self, project: Path, key: str, detail: str = "", **values: str) -> None:
        super().__init__(key, **values)
        self.project = project
        self.detail = detail
        message = f"{project}: {copy.text(key, **values)}"
        self.args = (f"{message}\n{detail}" if detail else message,)


def _refuse(project: Path, failed: CheckResult) -> ContextLoadError:
    return ContextLoadError(project, failed.key, failed.detail, **failed.values)


def load_context(
    project: Path, run: Runner, env: Mapping[str, str], target: str | None = None
) -> ProjectContext:
    """The context of the dbt project at `project`, from a fresh `dbt parse`.

    `target` is the dbt target to parse with; None means the profile default.
    """
    try:
        found = check_dbt(project, run)
        if isinstance(found, CheckResult):
            raise _refuse(project, found)
        dbt, _version = found
        no_project = check_project_file(project)
        if no_project is not None:
            raise _refuse(project, no_project)
        chosen = choose_target(project, target, env)
        if isinstance(chosen, CheckResult):
            raise _refuse(project, chosen)
        production = check_target(chosen)
        if production is not None:
            raise _refuse(project, production)
        parsed = parse_project(project, dbt, chosen, run)
    except (CommandTimeoutError, DbtCannotRunError) as exc:
        raise ContextLoadError(project, exc.key, **exc.values) from exc
    if isinstance(parsed, CheckResult):
        raise _refuse(project, parsed)
    # The production map that the guide saved, when there is one: it names the
    # tables that a script reads in production. Without it, the context has
    # the relations of the target alone.
    saved = load_production(project)
    production = None if isinstance(saved, CheckResult) else saved[1]
    return context_from_map(parsed, production)
