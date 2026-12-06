"""Read what dbt wrote after a run.

dbt writes `run_results.json` (schema v6) into its target folder. This module
turns the file into a small, typed result. A file that is missing, or that does
not have the shape we read, is one failure: `run.fail.no_results`.

Every result has a kind (the first part of its `unique_id`). A kind in
`_KINDS` is read. A kind in `_SKIPPED` is not read, on purpose. Any other kind
raises `run.fail.unknown_kind`: a result that this tool cannot judge must not
look like a clean run.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast, get_args

import yaml

from dbtw.core import copy
from dbtw.core.dbtrun import DbtContext, Runner, run_dbt

NodeStatus = Literal[
    "success", "pass", "fail", "error", "skipped", "warn", "no-op", "partial success"
]
_STATUSES: tuple[str, ...] = get_args(NodeStatus)
_KINDS = ("model", "seed", "snapshot", "test", "unit_test", "source", "operation")
# The results that are not read, on purpose: kind, and the statuses to skip
# (None: every status). An exposure and an analysis are not built or tested.
# An operation is a project hook (on-run-start, on-run-end): one that
# succeeded has nothing to show, but any other status is read, and an error
# counts as failed.
_SKIPPED: dict[str, frozenset[str] | None] = {
    "exposure": None,
    "analysis": None,
    "operation": frozenset({"success"}),
}
_FAILED = ("fail", "error", "partial success")  # partial success: some batches failed
_BUILT_KINDS = ("model", "seed", "snapshot")


@dataclass(frozen=True, slots=True)
class NodeResult:
    unique_id: str
    name: str
    kind: str
    status: NodeStatus
    rows: int | None
    failures: int | None
    message: str


@dataclass(frozen=True, slots=True)
class RunResults:
    nodes: tuple[NodeResult, ...]

    @property
    def built(self) -> int:
        return sum(1 for n in self.nodes if n.kind in _BUILT_KINDS and n.status == "success")

    @property
    def passed(self) -> int:
        return sum(1 for n in self.nodes if n.kind in ("test", "unit_test") and n.status == "pass")

    @property
    def failed(self) -> int:
        return sum(1 for n in self.nodes if n.status in _FAILED)

    @property
    def ok(self) -> bool:
        """No node failed. A run that built and tested nothing is ok too: see `empty`."""
        return self.failed == 0

    @property
    def empty(self) -> bool:
        """Nothing was built, nothing passed, and nothing failed."""
        return self.built == 0 and self.passed == 0 and self.failed == 0


def target_folder(project: Path, env: Mapping[str, str] | None = None) -> Path:
    """The folder where dbt writes its output.

    dbt reads `DBT_TARGET_PATH` first, then `target-path` of dbt_project.yml,
    else it uses `target` (issue #96). dbt recommends the variable in place of
    the key, which it marks as deprecated. A relative folder is read from the
    project root, as dbt reads it. `env` is the environment of the dbt
    command, `os.environ` when None: the tool starts dbt with its own
    environment.

    Raises `OSError`, `ValueError` or `yaml.YAMLError` when dbt_project.yml
    cannot be read or its `target-path` is not a string.
    """
    variable = (os.environ if env is None else env).get("DBT_TARGET_PATH", "")
    if variable.strip():
        return project / variable.strip()
    config = yaml.safe_load((project / "dbt_project.yml").read_text(encoding="utf-8"))
    value = config.get("target-path", "target") if isinstance(config, dict) else None
    if not isinstance(value, str):
        raise ValueError("target-path is not a string")
    return project / value


def _node(raw: dict[str, object]) -> NodeResult | None:
    unique_id = raw["unique_id"]
    status = raw["status"]
    if not isinstance(unique_id, str) or not isinstance(status, str):
        raise ValueError("unique_id and status must be strings")
    parts = unique_id.split(".")
    kind = parts[0]
    if kind in _SKIPPED:
        skipped = _SKIPPED[kind]
        if skipped is None or status in skipped:
            return None
    if kind not in _KINDS:
        raise copy.CopyError("run.fail.unknown_kind", kind=kind)
    if status not in _STATUSES:
        raise copy.CopyError("run.fail.unknown_status", status=status)
    adapter = raw.get("adapter_response")
    rows = adapter.get("rows_affected") if isinstance(adapter, dict) else None
    failures = raw.get("failures")
    message = raw.get("message")
    return NodeResult(
        unique_id=unique_id,
        # "kind.package.name", with ".hash" on generic tests.
        # A unit test is "unit_test.package.model.name".
        name=parts[-1] if parts[0] == "unit_test" else parts[2],
        kind=parts[0],
        status=cast(NodeStatus, status),
        rows=rows if isinstance(rows, int) else None,
        failures=failures if isinstance(failures, int) else None,
        message=message if isinstance(message, str) else "",
    )


Signature = tuple[int, int, int]


def _results_path(project: Path) -> Path:
    return target_folder(project) / "run_results.json"


def shown_path(project: Path, path: Path) -> str:
    """`path` as the person reads it: from the project root, with `/`."""
    return Path(os.path.relpath(path, project)).as_posix()


def _shown_results(project: Path) -> str:
    try:
        return shown_path(project, _results_path(project))
    except (OSError, ValueError, yaml.YAMLError):
        return "target/run_results.json"


def _signature(path: Path) -> Signature:
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


def results_signature(project: Path) -> Signature | None:
    """The (mtime in ns, size, inode) of `run_results.json` before a run, or None.

    None means that there is no file to compare with: the file is absent, or
    its path cannot be read. `read_run_results` then needs no stale check,
    because it raises `run.fail.no_results` for a missing or unreadable file.
    """
    try:
        return _signature(_results_path(project))
    except (OSError, ValueError, yaml.YAMLError):
        return None


def read_run_results(project: Path, *, earlier: Signature | None = None) -> RunResults:
    """Read `run_results.json` of the project. Raise `run.fail.no_results` if it is not usable.

    A status this tool does not know raises `run.fail.unknown_status`. A kind
    this tool does not know raises `run.fail.unknown_kind`.

    `earlier` is `results_signature` from before the run. dbt that stops
    before it writes the file leaves the file of an earlier run. A file with
    the same signature is that file, so it is `run.fail.no_results` too.
    """
    try:
        path = _results_path(project)
        if earlier is not None and _signature(path) == earlier:
            raise ValueError("dbt did not write the results file in this run")
        results = json.loads(path.read_text(encoding="utf-8"))["results"]
        nodes = tuple(n for n in (_node(raw) for raw in results) if n is not None)
    except (OSError, ValueError, KeyError, TypeError, IndexError, yaml.YAMLError) as error:
        raise copy.CopyError("run.fail.no_results", path=_shown_results(project)) from error
    return RunResults(nodes=nodes)


def summary_key(results: RunResults) -> tuple[str, dict[str, str]]:
    """The copy key and values for the one-line summary of a run."""
    if results.ok:
        key = copy.count_key("run.summary.ok", results.passed)
        return key, {"built": str(results.built), "passed": str(results.passed)}
    return "run.summary.failed", {"failed": str(results.failed)}


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _show_block(output: str) -> dict[str, object] | None:
    """The first JSON object in `output` that has a `show` list.

    dbt prints log lines first, then the JSON over many lines. Try every line
    that starts with `{` and decode from there.
    """
    decoder = json.JSONDecoder()
    offset = 0
    for line in output.splitlines(keepends=True):
        if line.lstrip().startswith("{"):
            try:
                value, _ = decoder.raw_decode(output, offset + len(line) - len(line.lstrip()))
            except ValueError:
                value = None
            if isinstance(value, dict) and isinstance(value.get("show"), list):
                return value
        offset += len(line)
    return None


_ERROR_HEADER = re.compile(
    r"^(?:(?:Runtime|Compilation|Database|Parsing|Dependency) Error\b|Error\b)"
)
_DETAIL_MAX = 300


def cap_detail(detail: str) -> str:
    """At most `_DETAIL_MAX` characters, cut at a word boundary, ending with an ellipsis."""
    if len(detail) <= _DETAIL_MAX:
        return detail
    cut = detail[: _DETAIL_MAX - 1]
    if not detail[_DETAIL_MAX - 1].isspace():
        cut = cut.rpartition(" ")[0] or cut
    return cut.rstrip() + "\u2026"


def dbt_detail(output: str, failed: bool) -> str:
    """What dbt said, without colour codes: the error block, else the last line.

    Capped with `cap_detail`.
    """
    lines = [line.rstrip() for line in _ANSI.sub("", output).splitlines()]
    if failed:
        for i, line in enumerate(lines):
            if _ERROR_HEADER.match(line.strip()):
                block: list[str] = []
                for following in lines[i + 1 :]:
                    if not following.strip():
                        break
                    block.append(following.strip())
                return cap_detail(" ".join(block) if block else line.strip())
    filled = [line.strip() for line in lines if line.strip()]
    return cap_detail(filled[-1]) if filled else ""


def show_rows(ctx: DbtContext, sql: str, limit: int, run: Runner) -> tuple[dict[str, object], ...]:
    """Run `sql` with `dbt show` and return its rows. Values keep dbt's JSON types.

    `sql` may use `{{ ref(...) }}`. A failed run, or output with no rows block,
    raises `run.fail.show`. The show writes no `run_results.json` and no
    `manifest.json` (`--no-write-json`): the results file of the build before
    it stays in the target folder.
    """
    done = run_dbt(
        ctx,
        "show",
        "--inline",
        sql,
        "--limit",
        str(limit),
        "--output",
        "json",
        "--log-format",
        "text",
        "--no-write-json",
        run=run,
    )
    block = _show_block(done.stdout) if done.returncode == 0 else None
    if block is None:
        detail = dbt_detail(done.stdout + "\n" + done.stderr, done.returncode != 0)
        raise copy.CopyError("run.fail.show", detail=detail)
    rows = cast(list[object], block["show"])
    if not all(isinstance(row, dict) for row in rows):
        raise copy.CopyError("run.fail.show_shape")
    return tuple(cast(dict[str, object], row) for row in rows)


def model_rows(
    ctx: DbtContext, model: str, limit: int, run: Runner
) -> tuple[dict[str, object], ...]:
    """The first `limit` rows of the table or view that dbt built for `model`.

    The query reads the relation (`select * from {{ ref(model) }}`), not the
    SQL of the model: `dbt show --select <model>` runs the SQL of the model
    again, and for an incremental model that SQL reads only the new rows. With
    defer (`dbt_command`), a `ref()` to a model that the development area has
    resolves to the development area, so the rows are the rows of the build.
    Read only. Errors as `show_rows`.
    """
    return show_rows(ctx, f"select * from {{{{ ref('{model}') }}}}", limit, run)
