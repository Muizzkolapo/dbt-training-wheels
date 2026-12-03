"""A stored build result is tied to the project map and the target it ran with."""

from __future__ import annotations

import pytest

from dbtw.core.dbtresults import NodeResult, RunResults
from dbtw.core.guide import BUILD_PAGES, Job
from dbtw.core.profiles import Target
from dbtw.web.guide_build import Builds, Finished, build_data

JOB = Job("j", writes=True, available=True, pages=BUILD_PAGES, build_select=("m",))
MODEL = NodeResult("model.p.m", "m", "model", "success", None, None, "")


def _target(name: str) -> Target:
    return Target(name=name, schema="s", adapter="duckdb", is_default=True)


def _builds() -> Builds:
    builds = Builds()
    builds.results[JOB.key] = Finished(RunResults((MODEL,)), 0, "", (100.0, "dev"))
    return builds


def test_a_result_with_the_current_stamp_is_shown_and_opens_next() -> None:
    builds = _builds()
    data = build_data("build", builds, JOB, _target("dev"), 100.0, None)
    assert data["summary"] == ("run.summary.ok", {"built": "1", "passed": "0"})
    assert data["blocked"] is False
    assert JOB.key in builds.results


@pytest.mark.parametrize(("parsed_at", "target"), [(101.0, "dev"), (100.0, "dev_two")])
def test_a_result_with_another_stamp_is_dropped(parsed_at: float, target: str) -> None:
    builds = _builds()
    data = build_data("build", builds, JOB, _target(target), parsed_at, None)
    assert (data["summary"], data["lines"], data["blocked"]) == (None, (), True)
    assert JOB.key not in builds.results
