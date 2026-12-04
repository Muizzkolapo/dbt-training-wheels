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
shows it. A failed run must never look ok. Next opens only when no node failed,
dbt exited with code 0, and the run built or tested something. A non-zero exit
code with no failed node shows `run.fail.exit`. A run that built and tested
nothing shows `run.fail.empty`.

Each stored result carries a stamp: the `parsed_at` of the project map and the
target name of its run. A page load drops a result whose stamp is not the
current one, so a re-parse or another target closes Next until the next build.

Before it runs dbt, the build checks the target again (`production_refusal`):
a target with a production name, or one whose project map writes where the
production map writes, starts no build. The setup check refuses such a target
too; the build does not trust that the check ran for the current target.

A build that cannot finish (no dbt, no production project map, a timeout, no
results file, a status this tool does not know) shows its copy text on the
page, with what dbt said when it said something. It removes the stored result,
so Next stays disabled. It never fails with a server error.

After a build that passed, the build reads the first `SAMPLE_ROWS` rows of
each model of `Job.sample` (the end models of the add job) with `dbt show`,
with the target and the production folder of the build
(`dbtresults.model_rows`). The page shows them as a table under the summary,
so the person can check the numbers. A `dbt show` that fails shows its copy
text in place of that table, and does not close Next: the build passed. The
rows are part of the stored result, so a later build replaces them.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from dbtw.core import copy
from dbtw.core.dbtresults import (
    RunResults,
    cap_detail,
    dbt_detail,
    model_rows,
    read_run_results,
    results_signature,
    summary_key,
)
from dbtw.core.dbtrun import DEFAULT_TIMEOUT, DbtContext, Runner, dbt_command, find_dbt
from dbtw.core.guide import Job
from dbtw.core.profiles import Target
from dbtw.core.projectmap import ProjectMap
from dbtw.core.setup import production_refusal, read_state_dir

Stamp = tuple[float, str]
"""The `parsed_at` of the project map and the target name that a build ran with."""


# The rows of each model of `Job.sample` that the build page shows.
SAMPLE_ROWS = 5


@dataclass(frozen=True, slots=True)
class Problem:
    """A copy key and its values, shown in place of a result. `detail` is what dbt said."""

    key: str
    values: Mapping[str, str] = field(default_factory=dict)
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Sample:
    """The first rows of one model after a build that passed, as text, or why dbt
    could not read them (`problem`). `columns` is empty when there is no row."""

    model: str
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    problem: Problem | None = None


@dataclass(frozen=True, slots=True)
class Finished:
    """A build that wrote its results: the results, dbt's exit code, what dbt said, its
    stamp, and the rows of each model of `Job.sample` (only after a build that passed)."""

    results: RunResults
    returncode: int
    detail: str
    stamp: Stamp
    samples: tuple[Sample, ...] = ()


@dataclass
class Builds:
    """The build lock of this server, and the last build and form token of each job."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    results: dict[str, Finished] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Line:
    """One node of a build. `failures` and `message` are empty when the status has none."""

    name: str
    status: str
    failures: str = ""
    message: str = ""


def build_now(
    builds: Builds,
    job: Job,
    token: str | None,
    project: Path,
    target: Target,
    project_map: ProjectMap,
    run: Runner,
) -> Problem | None:
    """Run the build of `job` once for `token`. None: go to the page (no problem to show).

    `project_map` is the current parse with `target`. Its `parsed_at` goes in
    the stamp, and the production check reads its relations.
    """
    if not job.build_select:
        return Problem("page.build.nothing")
    if token is None or builds.tokens.get(job.key) != token:
        return None
    del builds.tokens[job.key]
    if not builds.lock.acquire(blocking=False):
        return Problem("run.busy")
    try:
        builds.results.pop(job.key, None)
        return _build(builds, job, project, project_map, (project_map.parsed_at, target.name), run)
    finally:
        builds.lock.release()


# The texts of the setup check that the build page says in its own words. The
# setup text asks for the folder "here", but the build page has no folder field.
_ON_BUILD_PAGE = {"setup.fail.no_state": "run.fail.no_state"}

# The texts that say "Read the dbt output below", and their texts without it.
_BARE = {
    "run.fail.no_results": "run.fail.no_results.bare",
    "run.fail.unknown_status": "run.fail.unknown_status.bare",
    "run.fail.exit": "run.fail.exit.bare",
}


def _build(
    builds: Builds, job: Job, project: Path, project_map: ProjectMap, stamp: Stamp, run: Runner
) -> Problem | None:
    dbt = find_dbt(project)
    if dbt is None:
        return Problem("setup.fail.dbt_missing")
    ctx = DbtContext(dbt, project, stamp[1], read_state_dir(project))
    earlier = results_signature(project)
    try:
        command = dbt_command(ctx, "build", "--select", *job.build_select)
    except copy.CopyError as exc:
        return Problem(_ON_BUILD_PAGE.get(exc.key, exc.key), dict(exc.values))
    refused = production_refusal(project, stamp[1], project_map)
    if refused is not None:
        return Problem(_ON_BUILD_PAGE.get(refused.key, refused.key), dict(refused.values))
    try:
        done = run(command, project, DEFAULT_TIMEOUT)
    except OSError:  # the dbt process did not start: not found, not executable, ENOEXEC
        return Problem("setup.fail.dbt_missing")
    except copy.CopyError as exc:  # a timeout
        return Problem(exc.key, dict(exc.values))
    detail = dbt_detail(done.stdout + "\n" + done.stderr, done.returncode != 0)
    try:
        results = read_run_results(project, earlier=earlier)
    except copy.CopyError as exc:
        key = exc.key if detail else _BARE.get(exc.key, exc.key)
        return Problem(key, dict(exc.values), detail)
    finished = Finished(results, done.returncode, detail, stamp)
    if _ok(finished) and job.sample:
        samples = tuple(_sample(ctx, model, run) for model in job.sample)
        finished = replace(finished, samples=samples)
    builds.results[job.key] = finished
    return None


def _sample(ctx: DbtContext, model: str, run: Runner) -> Sample:
    """The first `SAMPLE_ROWS` rows of `model`, or the copy text of why dbt could not
    read them. Each row has the columns of the first row, in its order."""
    try:
        rows = model_rows(ctx, model, SAMPLE_ROWS, run)
    except OSError:  # the dbt process did not start
        return Sample(model, problem=Problem("setup.fail.dbt_missing"))
    except copy.CopyError as exc:  # dbt failed, a timeout, rows that this tool cannot read
        return Sample(model, problem=Problem(exc.key, dict(exc.values)))
    columns = tuple(rows[0]) if rows else ()
    if any(tuple(row) != columns for row in rows):
        return Sample(model, problem=Problem("run.fail.show_shape"))
    return Sample(model, columns, tuple(tuple(_cell(v) for v in row.values()) for row in rows))


def _cell(value: object) -> str:
    """One value of `dbt show --output json` as the page shows it."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _verdict(finished: Finished) -> Problem | None:
    """Why a build whose nodes did not fail is still not ok, or None when it is ok.

    dbt can exit with an error that no node shows: the exit code decides. A
    run that built and tested nothing proves nothing, so it is not ok either.
    """
    if not finished.results.ok:
        return None  # the summary and the node lines show the failure
    if finished.returncode != 0:
        key = "run.fail.exit" if finished.detail else _BARE["run.fail.exit"]
        return Problem(key, {}, finished.detail)
    if finished.results.empty:
        return Problem("run.fail.empty")
    return None


def _ok(finished: Finished) -> bool:
    """No node failed, dbt exited with code 0, and the run built or tested something."""
    return finished.results.ok and _verdict(finished) is None


def passed(builds: Builds, job_key: str, parsed_at: float, target: Target) -> RunResults | None:
    """The results of the last build of `job_key` when it passed, else None.

    A build passed when the build page opens Next after it: its stamp is
    (`parsed_at`, the target name), no node failed, dbt exited with code 0,
    and the run built or tested something. A your-turn page opens only then,
    and a pull request summary says "built" only then.
    """
    finished = builds.results.get(job_key)
    if finished is None or finished.stamp != (parsed_at, target.name):
        return None
    return finished.results if _ok(finished) else None


def build_data(
    key: str, builds: Builds, job: Job, target: Target, parsed_at: float, problem: Problem | None
) -> dict[str, object]:
    """The template values of the build page `key`. `blocked` disables Next.

    A stored result whose stamp is not (`parsed_at`, the target name) is dropped.
    """
    if key == "area":
        return {"target": target, "blocked": False}
    finished = builds.results.get(job.key)
    if finished is not None and finished.stamp != (parsed_at, target.name):
        del builds.results[job.key]
        finished = None
    results = finished.results if finished is not None else None
    verdict = _verdict(finished) if finished is not None else None
    if problem is None and builds.lock.locked():
        problem = Problem("run.busy")
    if problem is None:
        problem = verdict
    token = None
    if job.build_select:
        token = builds.tokens[job.key] = secrets.token_urlsafe(16)
    return {
        "select": job.build_select,
        "token": token,
        "problem": problem,
        "lines": _lines(results) if results is not None else (),
        "summary": summary_key(results) if results is not None and verdict is None else None,
        "failed": results is not None and not results.ok,
        "samples": finished.samples if finished is not None else (),
        "blocked": results is None or not results.ok or verdict is not None,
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
