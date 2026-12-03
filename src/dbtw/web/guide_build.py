"""What the build pages show, and the one build that "Build now" runs.

The area page names the development area: the target and its schema, as
project data. The build page runs `dbt build --select <the job's selection>`
with defer (`dbtw.core.dbtrun`), reads `run_results.json`, and lists one line
for each node: its name as project data, its status as copy. A summary line
follows.

Each click builds at most once. The server is single-threaded, so a second
click waits for the first build and then arrives. Each render of the build
page puts a new one-use token in the form (`run`). A POST uses the token of its
job before it runs dbt. A POST with no token, an unknown token or a used token
(a second click, a browser refresh) starts nothing and goes to the page, which
shows the stored result. A lock is the second guard: while it is held, a POST
and the page show `run.busy`.

The last result of each job stays on `GuideState.builds`, so a later page load
shows it. Next opens only when that result is `ok`.

A build that cannot finish (no dbt, no production project map, a timeout, no
results file, a status this tool does not know) shows its copy text on the
page, with what dbt said when it said something. It removes the stored result,
so Next stays disabled. It never fails with a server error.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtresults import (
    RunResults,
    cap_detail,
    dbt_detail,
    read_run_results,
    results_signature,
    summary_key,
)
from dbtw.core.dbtrun import DbtContext, Runner, find_dbt, run_dbt
from dbtw.core.guide import Job
from dbtw.core.profiles import Target
from dbtw.core.setup import read_state_dir


@dataclass
class Builds:
    """The build lock of this server, and the last result and form token of each job."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    results: dict[str, RunResults] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)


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
    builds: Builds, job: Job, token: str | None, project: Path, target: Target, run: Runner
) -> Problem | None:
    """Run the build of `job` once for `token`. None: go to the page (no problem to show)."""
    if not job.build_select:
        return Problem("page.build.nothing")
    if token is None or builds.tokens.get(job.key) != token:
        return None
    del builds.tokens[job.key]
    if not builds.lock.acquire(blocking=False):
        return Problem("run.busy")
    try:
        builds.results.pop(job.key, None)
        return _build(builds, job, project, target, run)
    finally:
        builds.lock.release()


# The texts that say "Read the dbt output below", and their texts without it.
_BARE = {
    "run.fail.no_results": "run.fail.no_results.bare",
    "run.fail.unknown_status": "run.fail.unknown_status.bare",
}


def _build(builds: Builds, job: Job, project: Path, target: Target, run: Runner) -> Problem | None:
    dbt = find_dbt(project)
    if dbt is None:
        return Problem("setup.fail.dbt_missing")
    ctx = DbtContext(dbt, project, target.name, read_state_dir(project))
    earlier = results_signature(project)
    try:
        done = run_dbt(ctx, "build", "--select", *job.build_select, run=run)
    except OSError:  # not found, not executable, not a program (ENOEXEC)
        return Problem("setup.fail.dbt_missing")
    except copy.CopyError as exc:
        return Problem(exc.key, dict(exc.values))
    try:
        builds.results[job.key] = read_run_results(project, earlier=earlier)
    except copy.CopyError as exc:
        detail = dbt_detail(done.stdout + "\n" + done.stderr, done.returncode != 0)
        key = exc.key if detail else _BARE.get(exc.key, exc.key)
        return Problem(key, dict(exc.values), detail)
    return None


def build_data(
    key: str, builds: Builds, job: Job, target: Target, problem: Problem | None
) -> dict[str, object]:
    """The template values of the build page `key`. `blocked` disables Next."""
    if key == "area":
        return {"target": target, "blocked": False}
    results = builds.results.get(job.key)
    if problem is None and builds.lock.locked():
        problem = Problem("run.busy")
    token = None
    if job.build_select:
        token = builds.tokens[job.key] = secrets.token_urlsafe(16)
    return {
        "select": job.build_select,
        "token": token,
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
