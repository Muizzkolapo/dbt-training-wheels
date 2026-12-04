"""The build refuses a target that writes where production writes, also after the setup check.

The setup check refuses such a target (row 4). The build checks again with the
project map of the current target and the production map, so a guide state
that is wrong for any reason cannot write to production.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.prod_state import production_manifest

from dbtw.core.dbtrun import Completed
from dbtw.core.guide import BUILD_PAGES, Job
from dbtw.core.profiles import Target
from dbtw.core.projectmap import ProjectMap, load_map
from dbtw.core.setup import settings_path
from dbtw.web.guide_build import Builds, Problem, build_now

# `sample`: a build that passed reads rows with `dbt show`. A refused build
# runs no dbt command, so no `dbt show` either.
JOB = Job(
    "j",
    writes=True,
    available=True,
    pages=BUILD_PAGES,
    build_select=("fct_orders",),
    sample=("fct_orders",),
)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        self.calls.append(tuple(args))
        return Completed(0, "", "")


@pytest.fixture
def project(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Path:
    dbt = guide_project / ".venv" / "bin" / "dbt"
    dbt.parent.mkdir(parents=True)
    dbt.write_text("")
    state = tmp_path / "ci-state"
    production_manifest(guide_manifest, state / "manifest.json")
    path = settings_path(guide_project)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"state_dir": str(state)}))
    return guide_project


def _build(project: Path, target: str, project_map: ProjectMap, run: Recorder) -> Problem | None:
    builds = Builds()
    builds.tokens[JOB.key] = "t"
    chosen = Target(name=target, schema="s", adapter="duckdb", is_default=True)
    return build_now(builds, JOB, "t", project, chosen, project_map, run)


def test_the_build_refuses_a_map_that_writes_to_production(project: Path, tmp_path: Path) -> None:
    state = Path(json.loads(settings_path(project).read_text())["state_dir"])
    writes_to_production = load_map(project, state / "manifest.json")
    run = Recorder()
    problem = _build(project, "live", writes_to_production, run)
    assert problem == Problem(
        "setup.fail.writes_to_production",
        {"name": "live", "relation": "guide_shop.analytics.country_codes"},
    )
    assert run.calls == []


def test_the_build_runs_with_a_map_that_writes_to_the_development_schema(
    project: Path, guide_manifest: Path
) -> None:
    run = Recorder()
    problem = _build(project, "dev", load_map(project, guide_manifest), run)
    # The recorder writes no results file: the build ran, then found no results.
    assert problem is not None and problem.key == "run.fail.no_results.bare"
    assert [c[1:3] for c in run.calls] == [("build", "--select")]
    assert ("--target", "dev") == run.calls[0][4:6]


def test_the_build_refuses_a_production_map_that_it_cannot_read(
    project: Path, guide_manifest: Path
) -> None:
    state = Path(json.loads(settings_path(project).read_text())["state_dir"])
    (state / "manifest.json").write_text("{", encoding="utf-8")
    run = Recorder()
    problem = _build(project, "dev", load_map(project, guide_manifest), run)
    assert problem == Problem("setup.fail.state_unreadable", {"folder": str(state)})
    assert run.calls == []
