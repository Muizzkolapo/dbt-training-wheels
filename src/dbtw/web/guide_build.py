"""What the build pages show, and the one build that "Build now" runs.

The area page names the development area: the target and its schema, as
project data. The build page runs `dbt build --select <the job's selection>`
with defer (`dbtw.core.dbtrun`), reads `run_results.json`, and lists one line
for each node: its name as project data, its status as copy. A summary line
follows.

One build runs at a time on this server. A second click while a build runs
shows `run.busy` and starts nothing. The last result of each job stays on
`GuideState.builds`, so a later page load shows it. Next opens only when that
result is `ok`.

A build that cannot finish (no dbt, no production project map, a timeout, no
results file, a status this tool does not know) shows its copy text on the
page. It removes the stored result, so Next stays disabled. It never fails with
a server error.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtresults import RunResults, cap_detail, dbt_detail, read_run_results, summary_key
from dbtw.core.dbtrun import Completed, DbtContext, Runner, find_dbt, run_dbt
from dbtw.core.guide import Job
from dbtw.core.profiles import Target
from dbtw.core.setup import read_state_dir


@dataclass
class Builds:
    """The build lock of this server and the last build result of each job."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    results: dict[str, RunResults] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Problem:
    """A copy key and its values, shown in place of a result. `detail` is what dbt said."""

    key: str
    values: Mapping[str, str] = field(default_factory=dict)
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Line:
    """One node of a build. `failures` and `message` are empty when the status has none."""

    name: str
    status: str
    failures: str = ""
    message: str = ""


def build_now(
    builds: Builds, job: Job, project: Path, target: Target, run: Runner
) -> Problem | None:
    """Run the build of `job`, unless one runs. None when dbt wrote a result."""
    if not job.build_select:
        return Problem("page.build.nothing")
    if not builds.lock.acquire(blocking=False):
        return Problem("run.busy")
    try:
        builds.results.pop(job.key, None)
        return _build(builds, job, project, target, run)
    finally:
        builds.lock.release()


def _build(builds: Builds, job: Job, project: Path, target: Target, run: Runner) -> Problem | None:
    dbt = find_dbt(project)
    if dbt is None:
        return Problem("setup.fail.dbt_missing")
    ctx = DbtContext(dbt, project, target.name, read_state_dir(project))
    done: Completed | None = None
    started = time.time()
    try:
        done = run_dbt(ctx, "build", "--select", *job.build_select, run=run)
        builds.results[job.key] = read_run_results(project, not_before=started)
    except (FileNotFoundError, PermissionError):
        return Problem("setup.fail.dbt_missing")
    except copy.CopyError as exc:
        detail = dbt_detail(done.stdout + "\n" + done.stderr, True) if done else ""
        return Problem(exc.key, dict(exc.values), detail)
    return None


def build_data(
    key: str, builds: Builds, job: Job, target: Target, problem: Problem | None
) -> dict[str, object]:
    """The template values of the build page `key`. `blocked` disables Next."""
    if key == "area":
        return {"target": target, "blocked": False}
    results = builds.results.get(job.key)
    return {
        "select": job.build_select,
        "problem": problem,
        "lines": _lines(results) if results is not None else (),
        "summary": summary_key(results) if results is not None else None,
        "failed": results is not None and not results.ok,
        "blocked": results is None or not results.ok,
    }


def _lines(results: RunResults) -> tuple[Line, ...]:
    return tuple(
        Line(
            node.name,
            node.status,
            str(node.failures) if node.status == "fail" and node.failures is not None else "",
            cap_detail(node.message) if node.status == "error" else "",
        )
        for node in results.nodes
    )
