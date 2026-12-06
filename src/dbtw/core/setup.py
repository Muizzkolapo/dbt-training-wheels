"""The setup check: seven checks that must pass before a person opens a job.

The rows are reported in order 1 to 7 and the check stops at the first failure.
One rule changes the order of the work, not the order of the report: no dbt
command runs with a target whose name is a production name. That part of row 4
is decided before row 3 runs `dbt debug`.

Row 4 has a second rule, which does not depend on the name: the target must
not write where production writes. It compares two project maps, so it is
decided after row 5 (the parse with the target) and row 7 (the production
map). When it fails, the report is rows 1 to 3 and the failed row 4.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from dbtw.core import copy
from dbtw.core.dbtresults import shown_path, target_folder
from dbtw.core.dbtrun import (
    DEFAULT_TIMEOUT,
    CommandTimeoutError,
    Completed,
    DbtContext,
    Runner,
    dbt_command,
    find_dbt,
)
from dbtw.core.gitops import GitError, repo_root, run_git
from dbtw.core.profiles import (
    ProfilesNotFoundError,
    ProjectProfileMissingError,
    SettingsFileError,
    Target,
    list_targets,
    looks_like_production,
)
from dbtw.core.projectmap import ProjectMap, load_map

_EXCLUDE_LINE = ".dbtw/"
_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?\S*")
_INSTALLED = re.compile(r"installed:\s*(\S+)")


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One row of the check. `key` and `values` make the copy text of the row."""

    row: int
    ok: bool
    key: str
    values: Mapping[str, str] = field(default_factory=dict[str, str])
    detail: str = ""

    @property
    def message(self) -> str:
        return copy.text(self.key, **self.values)


@dataclass(frozen=True, slots=True)
class SetupReport:
    results: tuple[CheckResult, ...]
    target: Target | None

    @property
    def ready(self) -> bool:
        return len(self.results) == 7 and all(r.ok for r in self.results)


def settings_path(project: Path) -> Path:
    return project / ".dbtw" / "settings.json"


class NotAGitRepositoryError(copy.CopyError, RuntimeError):
    """The folder is not inside a git repository. The message is the spec text."""

    def __init__(self) -> None:
        super().__init__("setup.fail.not_repo_root")


class DbtCannotRunError(copy.CopyError, RuntimeError):
    """dbt is not at its path any more, or it is not executable."""

    def __init__(self) -> None:
        super().__init__("setup.fail.dbt_missing")


def _run_dbt(command: Sequence[str], project: Path, run: Runner) -> Completed:
    try:
        return run(command, project, DEFAULT_TIMEOUT)
    except (FileNotFoundError, PermissionError) as exc:
        raise DbtCannotRunError from exc


class StateFolderError(copy.CopyError, ValueError):
    """The folder that a person gave holds no manifest.json."""

    def __init__(self, folder: Path) -> None:
        super().__init__("setup.fail.state_folder", folder=str(folder))


class StateIsTargetError(copy.CopyError, ValueError):
    """The folder that a person gave is dbt's own output folder, or a folder in it."""

    def __init__(self, folder: Path) -> None:
        super().__init__("setup.fail.state_is_target", folder=str(folder))


class TargetPathError(copy.CopyError, ValueError):
    """dbt_project.yml cannot be read, or its `target-path` is not a string."""

    def __init__(self) -> None:
        super().__init__("setup.fail.target_path")


def _output_folders(project: Path) -> tuple[Path, ...]:
    """The folders where dbt writes for `project`: `target`, and `target-path` when it is set.

    `target` is always refused: it is dbt's default, and a project that later
    removes `target-path` writes there again. A dbt_project.yml that cannot be
    read, or a `target-path` that is not a string, raises `TargetPathError`.
    """
    try:
        configured = target_folder(project).resolve()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise TargetPathError from exc
    return ((project / "target").resolve(), configured)


class StateWriteError(copy.CopyError, RuntimeError):
    """The git exclude file or the settings file cannot be written."""

    def __init__(self, path: Path) -> None:
        super().__init__("setup.fail.state_write", path=str(path))


def save_state_dir(project: Path, state_dir: Path, run: Runner) -> None:
    """Remember the folder of the production project map, and keep it out of git.

    `~` is expanded, and a relative folder is read from `project`, not from the
    folder where the server started. Git says where its exclude file is, so a
    worktree or a submodule works. Nothing is written when `project` is not in
    a repository, when the folder is dbt's own output folder or a folder in it
    (`StateIsTargetError`: a dev build would overwrite the manifest it defers
    to), or when the folder has no manifest.json. The exclude line is
    written first, so a failed write of it leaves no settings file. A failed
    read or write of either file raises `StateWriteError` with its path.
    """
    found = run_git(["rev-parse", "--git-path", "info/exclude"], project, run)
    if found.returncode != 0 or not found.stdout.strip():
        raise NotAGitRepositoryError
    folder = (project / state_dir.expanduser()).resolve()
    if any(folder.is_relative_to(output) for output in _output_folders(project)):
        raise StateIsTargetError(folder)
    if not (folder / "manifest.json").is_file():
        raise StateFolderError(folder)
    exclude = project / found.stdout.strip()
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        if _EXCLUDE_LINE not in lines:
            lines.append(_EXCLUDE_LINE)
            exclude.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise StateWriteError(exclude) from exc
    path = settings_path(project)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"state_dir": str(folder)}), encoding="utf-8")
    except OSError as exc:
        raise StateWriteError(path) from exc


_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_STAMP = re.compile(r"^\d{2}:\d{2}:\d{2}\s+")
_FAILED_CHECKS = re.compile(r"^\d+ checks? failed:$")
_DETAIL_LINES = 8


def _plain_lines(output: str) -> list[str]:
    """The lines of dbt's output without colour codes and without the time in front."""
    return [_STAMP.sub("", _ANSI.sub("", line)).rstrip() for line in output.splitlines()]


def error_detail(output: str) -> str:
    """What dbt says went wrong: the error line and the lines that explain it.

    dbt prints a heading ("Compilation Error", "1 check failed:") and the
    reason on the next lines. The heading alone does not tell a person what
    to do, so the detail is the heading and at most eight lines after it.
    `dbt debug` puts its reason after "N check(s) failed:", and that line
    starts the detail. Without either, the detail is the last non-empty line.
    """
    lines = _plain_lines(output)
    start = next((i for i, line in enumerate(lines) if _FAILED_CHECKS.match(line.strip())), None)
    if start is not None:
        start += 1
    else:
        start = next((i for i, line in enumerate(lines) if "Error" in line), None)
    if start is None:
        kept = [line.strip() for line in lines if line.strip()]
        return kept[-1] if kept else ""
    detail = [line.strip() for line in lines[start:] if line.strip()]
    return "\n".join(detail[:_DETAIL_LINES])


def _asks_for_deps(output: str) -> bool:
    return "dbt deps" in output and "dbt_packages" in output


# What dbt says when the adapter package of the profile is not installed.
_NO_ADAPTER = "Could not find adapter type"

# The kinds of node that make a table or a view in production.
_RELATIONS = frozenset({"model", "seed", "snapshot"})


def _ok(row: int, **values: str) -> CheckResult:
    return CheckResult(row, True, f"setup.ok.{row}", values)


def _fail(row: int, key: str, detail: str = "", **values: str) -> CheckResult:
    return CheckResult(row, False, key, values, detail)


def _failed(row: int, error: copy.CopyError) -> CheckResult:
    return CheckResult(row, False, error.key, error.values)


def _dbt_version(output: str) -> str:
    installed = _INSTALLED.search(output)
    if installed:
        return installed.group(1)
    found = _VERSION.search(output)
    return found.group(0) if found else ""


def _is_fusion(output: str) -> bool:
    """True when the first non-empty line of `dbt --version` names dbt Fusion.

    The tool needs dbt-core: Fusion refuses the duckdb adapter, and the tool
    has no tests for the project map that Fusion writes.
    """
    first = next((line.strip() for line in output.splitlines() if line.strip()), "")
    return first.lower().startswith("dbt-fusion")


def check_dbt(project: Path, run: Runner) -> tuple[Path, str] | CheckResult:
    """The dbt to run and its version, or why the tool cannot use it (row 1).

    The setup check and `load_context` use this one function. A dbt that
    cannot start raises `DbtCannotRunError`; a timeout raises
    `CommandTimeoutError`.
    """
    dbt = find_dbt(project)
    if dbt is None:
        return _fail(1, "setup.fail.dbt_missing")
    # Not through dbt_command: `--version` has no target, so no target rule applies.
    version = _run_dbt([str(dbt), "--version"], project, run)
    if version.returncode != 0:
        return _fail(1, "setup.fail.dbt_missing")
    printed = version.stdout + "\n" + version.stderr
    if _is_fusion(printed):
        return _fail(1, "setup.fail.dbt_fusion", version=_dbt_version(printed))
    return dbt, _dbt_version(printed)


def check_project_file(project: Path) -> CheckResult | None:
    """None when the folder has a dbt_project.yml, else the row 2 failure."""
    if (project / "dbt_project.yml").is_file():
        return None
    return _fail(2, "setup.fail.no_project")


def check_target(target: Target) -> CheckResult | None:
    """None when the target name is not a production name, else the row 4 failure."""
    if looks_like_production(target.name):
        return _fail(4, "setup.fail.production", name=target.name)
    return None


# The kinds whose relations the production rule compares. A snapshot is not
# compared: a snapshot with `target_schema` writes to one schema for every
# target by design, so it does not show which target is production.
_COMPARED_KINDS = frozenset({"model", "seed"})


def _written(project_map: ProjectMap) -> dict[tuple[str, ...], tuple[str, str, str]]:
    """The relations that dbt writes for the map, by the relation in lower case."""
    return {
        tuple(part.casefold() for part in node.relation): node.relation
        for node in project_map.nodes.values()
        if node.kind in _COMPARED_KINDS
        and node.relation is not None
        and node.materialized != "ephemeral"
    }


def shared_relation(target_map: ProjectMap, production: ProjectMap) -> str | None:
    """A relation that both maps write, as `database.schema.name`, or None.

    `target_map` is the parse with the selected target. A relation is the
    database, the schema and the name (dbt's `alias`) of a model or a seed
    that is not ephemeral. The comparison ignores case: an unquoted name is
    one table in each case. When several relations are shared, the first in
    sorted order is given, so the text is the same on each check.
    """
    written = _written(target_map)
    shared = sorted(written.keys() & _written(production).keys())
    if not shared:
        return None
    return ".".join(part for part in written[shared[0]] if part)


_SCHEMA_MACRO = re.compile(r"macro\s+generate_schema_name\s*\(")


def schema_macro(project_map: ProjectMap) -> bool:
    """True when the project has its own `generate_schema_name` macro.

    That macro decides the schema of each model. It can send every target
    to one schema, and then no other target writes elsewhere (ngods,
    issue #78). A file that the tool cannot read counts as no macro.
    """
    for folder in project_map.paths.macros:
        base = project_map.root / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*.sql"):
            try:
                if _SCHEMA_MACRO.search(path.read_text(encoding="utf-8")):
                    return True
            except (OSError, UnicodeDecodeError):
                continue
    return False


def check_writes(
    target_name: str, target_map: ProjectMap, production: ProjectMap
) -> CheckResult | None:
    """None when the target writes nowhere that production writes, else the row 4 failure.

    When the project has its own `generate_schema_name` macro, the text says
    that the macro decides the schema: another target alone cannot fix it.
    """
    relation = shared_relation(target_map, production)
    if relation is None:
        return None
    key = (
        "setup.fail.writes_to_production.macro"
        if schema_macro(target_map)
        else "setup.fail.writes_to_production"
    )
    return _fail(4, key, name=target_name, relation=relation)


def choose_target(
    project: Path, target_name: str | None, env: Mapping[str, str]
) -> Target | CheckResult:
    """The target given by name, else the profile default (row 3).

    The setup check and `load_context` use this one function.
    """
    try:
        targets = list_targets(project, env)
    except (ProfilesNotFoundError, ProjectProfileMissingError, SettingsFileError) as exc:
        return _failed(3, exc)
    if target_name is not None:
        chosen = next((t for t in targets if t.name == target_name), None)
    else:
        chosen = next((t for t in targets if t.is_default), None)
    if chosen is None and target_name is None:
        # The file is there and has targets, but none of them is the default
        # that the tool can read (issue #98).
        return _fail(3, "setup.fail.no_default_target")
    if chosen is None:
        return _fail(3, "setup.fail.no_connection")
    return chosen


def parse_project(
    project: Path, dbt: Path, target: Target, run: Runner
) -> ProjectMap | CheckResult:
    """Run `dbt parse` and read the project map, or say why that failed (row 5).

    The setup check and each guide page load use this one function, so the two
    cannot judge a parse differently.
    """
    try:
        done = _run_dbt(
            dbt_command(DbtContext(dbt, project, target.name, None), "parse"), project, run
        )
    except (CommandTimeoutError, DbtCannotRunError) as exc:
        return _failed(5, exc)
    if done.returncode != 0:
        output = done.stdout + "\n" + done.stderr
        if _asks_for_deps(output):
            return _fail(5, "setup.fail.parse.deps", error_detail(output))
        return _fail(5, "setup.fail.parse", error_detail(output))
    try:
        manifest = project_manifest(project)
    except TargetPathError as exc:
        return _failed(5, exc)
    shown = shown_path(project, manifest)
    if not manifest.is_file():
        return _fail(5, "setup.fail.parse.no_manifest", path=shown)
    try:
        return load_map(project, manifest)
    except copy.CopyError as exc:
        return _failed(5, exc)
    except (OSError, ValueError, KeyError, TypeError):
        return _fail(5, "setup.fail.parse.unreadable", path=shown)


def project_manifest(project: Path) -> Path:
    """The manifest.json that `dbt parse` writes for `project`, in its target folder.

    The folder comes from `DBT_TARGET_PATH`, else `target-path`, else
    `target` (`target_folder`, issue #96). A dbt_project.yml that cannot be
    read, or a `target-path` that is not a string, raises `TargetPathError`.
    """
    try:
        return target_folder(project) / "manifest.json"
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise TargetPathError from exc


def _row_6(project: Path, run: Runner) -> CheckResult:
    try:
        root = repo_root(project, run)
    except GitError as exc:
        return _failed(6, exc)
    if root is None:
        return _fail(6, "setup.fail.not_repo_root")
    if root.resolve() != project.resolve():
        # A dbt project in a sub-folder of the team's repository (issue #72).
        # Git finds the repository from the project folder, and each path of
        # the tool is a path from the project folder.
        return CheckResult(6, True, "setup.ok.6.sub", {"root": str(root)})
    return _ok(6)


def read_state_dir(project: Path) -> Path | None:
    """The saved folder of the production project map, or None when no folder is saved.

    A settings file that cannot be read counts as no folder: the setup check
    row 7 and every deferred dbt command then say `setup.fail.no_state`.
    """
    try:
        settings = json.loads(settings_path(project).read_text(encoding="utf-8"))
        return Path(settings["state_dir"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_production(project: Path) -> tuple[Path, ProjectMap] | CheckResult:
    """The saved state folder and its production map, or the row 7 failure.

    The setup check row 7 and the build (`production_refusal`) use this one
    function.
    """
    no_state = _fail(7, "setup.fail.no_state")
    folder = read_state_dir(project)
    if folder is None:
        return no_state
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        return no_state
    try:
        return folder, load_map(project, manifest)
    except copy.CopyError as exc:
        return _failed(7, exc)
    except (OSError, ValueError, KeyError, TypeError):
        return _fail(7, "setup.fail.state_unreadable", folder=str(folder))


def production_refusal(
    project: Path, target_name: str, target_map: ProjectMap
) -> CheckResult | None:
    """Why dbt must not build with the target, or None when it can.

    `target_map` is the parse with the target. The build and each new parse
    of the guide check again with this function, so a target that the setup
    check did not pass cannot write: a production map that is gone or cannot
    be read, or a relation that production writes. The name rule is in
    `dbt_command`, which refuses a production name for every dbt command.
    """
    loaded = load_production(project)
    if isinstance(loaded, CheckResult):
        return loaded
    return check_writes(target_name, target_map, loaded[1])


def run_setup(
    project: Path, target_name: str | None, run: Runner, env: Mapping[str, str]
) -> SetupReport:
    """Run rows 1 to 7 in order and stop at the first failure."""
    results: list[CheckResult] = []
    row = 1
    try:
        found = check_dbt(project, run)
        if isinstance(found, CheckResult):
            return SetupReport((found,), None)
        dbt, version = found
        results.append(_ok(1, version=version))

        row = 2
        no_project = check_project_file(project)
        if no_project is not None:
            results.append(no_project)
            return SetupReport(tuple(results), None)
        results.append(_ok(2))

        row = 3
        chosen = choose_target(project, target_name, env)
        if isinstance(chosen, CheckResult):
            results.append(chosen)
            return SetupReport(tuple(results), None)
        target = chosen

        row = 4
        production = check_target(target)
        if production is not None:
            results.append(production)
            return SetupReport(tuple(results), target)

        row = 3
        debug = _run_dbt(
            dbt_command(DbtContext(dbt, project, target.name, None), "debug"), project, run
        )
        if debug.returncode != 0:
            detail = error_detail(debug.stdout + "\n" + debug.stderr)
            if _NO_ADAPTER in debug.stdout + debug.stderr:
                # Not a connection problem: the adapter package is not
                # installed (issue #98).
                results.append(_fail(3, "setup.fail.no_adapter", detail, adapter=target.adapter))
            else:
                results.append(_fail(3, "setup.fail.connect", detail))
            return SetupReport(tuple(results), target)
        if target.schema is None:
            results.append(
                CheckResult(3, True, "setup.ok.3.default_schema", {"target": target.name})
            )
        else:
            results.append(_ok(3, target=target.name, schema=target.schema))
        results.append(_ok(4, target=target.name))

        row = 5
        target_map = parse_project(project, dbt, target, run)
        if isinstance(target_map, CheckResult):
            results.append(target_map)
            return SetupReport(tuple(results), target)
        count = sum(1 for n in target_map.nodes.values() if n.kind == "model")
        results.append(
            CheckResult(5, True, copy.count_key("setup.ok.5", count), {"count": str(count)})
        )

        row = 6
        results.append(_row_6(project, run))
        if not results[-1].ok:
            return SetupReport(tuple(results), target)

        row = 7
        loaded = load_production(project)
        if isinstance(loaded, CheckResult):
            results.append(loaded)
            return SetupReport(tuple(results), target)
        folder, production = loaded
        # A production map with no table or view is valid for a new project,
        # but it can also be the wrong file. The row says so (issue #98).
        empty = not any(n.kind in _RELATIONS for n in production.nodes.values())
        results.append(
            CheckResult(
                7, True, "setup.ok.7.empty" if empty else "setup.ok.7", {"folder": str(folder)}
            )
        )

        writes = check_writes(target.name, target_map, production)
        if writes is not None:
            return SetupReport((*results[:3], writes), target)
        return SetupReport(tuple(results), target)
    except (CommandTimeoutError, DbtCannotRunError) as exc:
        results.append(_failed(row, exc))
        return SetupReport(tuple(results), None)
