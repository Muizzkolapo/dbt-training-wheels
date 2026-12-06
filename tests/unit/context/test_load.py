"""`load_context`: the one way to get a project context, through dbt.

Every test hands it a fake runner (`tests.fake_dbt.FakeDbt`), so no real dbt
runs. The project is a copy of a fixture project with a `.venv/bin/dbt` file,
which `find_dbt` prefers to the dbt on PATH.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.fake_dbt import PROJECTS, FakeDbt, write_profiles

from dbtw.core import copy
from dbtw.core.context.load import ContextLoadError, load_context
from dbtw.core.dbtrun import CommandTimeoutError, Completed


def _project(tmp_path: Path, name: str = "jaffle_shop", with_dbt: bool = True) -> Path:
    project = tmp_path / name
    shutil.copytree(PROJECTS / name, project)
    if with_dbt:
        dbt = project / ".venv" / "bin" / "dbt"
        dbt.parent.mkdir(parents=True)
        dbt.write_text("")
    return project


def _env(tmp_path: Path) -> dict[str, str]:
    return {"DBT_PROFILES_DIR": str(write_profiles(tmp_path / "profiles").parent)}


def _refusal(
    project: Path, run: FakeDbt, env: dict[str, str], target: str | None = None
) -> ContextLoadError:
    with pytest.raises(ContextLoadError) as caught:
        load_context(project, run, env, target)
    return caught.value


def test_load_context_uses_dbt_command(tmp_path: Path) -> None:
    project = _project(tmp_path)
    run = FakeDbt()

    ctx = load_context(project, run, _env(tmp_path))

    dbt = str(project / ".venv" / "bin" / "dbt")
    assert run.calls == [[dbt, "--version"], [dbt, "parse", "--target", "dev"]]
    assert ctx.project_name == "jaffle_shop"
    assert ctx.root == project
    assert "stg_orders" in {m.name for m in ctx.existing_models}


def test_load_context_parses_with_the_target_that_was_given(tmp_path: Path) -> None:
    project = _project(tmp_path, "guide_shop")
    run = FakeDbt()
    # guide_shop's own profiles.yml has `dev` (the default) and `prod`; add `ci`.
    profiles = project / "profiles.yml"
    profiles.write_text(
        profiles.read_text().replace(
            "    prod:", "    ci:\n      type: duckdb\n      path: x.duckdb\n    prod:"
        )
    )

    ctx = load_context(project, run, {}, target="ci")

    assert run.calls[-1][1:] == ["parse", "--target", "ci"]
    assert ctx.project_name == "guide_shop"


def test_load_context_refuses_when_no_dbt_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    project = _project(tmp_path, with_dbt=False)
    run = FakeDbt()

    refusal = _refusal(project, run, _env(tmp_path))

    assert refusal.key == "setup.fail.dbt_missing"
    assert run.calls == []


def test_load_context_refuses_a_dbt_whose_version_fails(tmp_path: Path) -> None:
    class Broken(FakeDbt):
        def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
            self.calls.append(list(args))
            return Completed(1, "", "boom")

    refusal = _refusal(_project(tmp_path), Broken(), _env(tmp_path))

    assert refusal.key == "setup.fail.dbt_missing"


def test_load_context_refuses_dbt_fusion(tmp_path: Path) -> None:
    run = FakeDbt(version="dbt-fusion 2.0.0-preview.45\n")

    refusal = _refusal(_project(tmp_path), run, _env(tmp_path))

    assert refusal.key == "setup.fail.dbt_fusion"
    assert refusal.values == {"version": "2.0.0-preview.45"}
    assert all("parse" not in call for call in run.calls)


def test_load_context_refuses_a_folder_without_dbt_project_yml(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "dbt_project.yml").unlink()

    refusal = _refusal(project, FakeDbt(), _env(tmp_path))

    assert refusal.key == "setup.fail.no_project"


def test_load_context_refuses_when_there_is_no_profiles_file(tmp_path: Path) -> None:
    refusal = _refusal(_project(tmp_path), FakeDbt(), {"HOME": str(tmp_path)})

    assert refusal.key == "setup.fail.no_connection"


def test_load_context_refuses_a_target_the_profile_does_not_have(tmp_path: Path) -> None:
    refusal = _refusal(_project(tmp_path), FakeDbt(), _env(tmp_path), target="nosuch")

    assert refusal.key == "setup.fail.no_connection"


def test_load_context_refuses_a_production_target_before_dbt_parses(tmp_path: Path) -> None:
    project = _project(tmp_path, "guide_shop")
    run = FakeDbt()

    refusal = _refusal(project, run, {}, target="prod")

    assert refusal.key == "setup.fail.production"
    assert refusal.values == {"name": "prod"}
    assert all("parse" not in call for call in run.calls)


def test_load_context_shows_the_parse_failure_and_its_reason(tmp_path: Path) -> None:
    run = FakeDbt(parse=Completed(2, "", "Compilation Error in model x\n  more"))
    project = _project(tmp_path)

    refusal = _refusal(project, run, _env(tmp_path))

    assert refusal.key == "setup.fail.parse"
    assert refusal.detail == "Compilation Error in model x\nmore"
    assert str(refusal) == (
        f"{project}: {copy.text('setup.fail.parse')}\nCompilation Error in model x\nmore"
    )


def test_load_context_refuses_a_parse_that_wrote_no_map(tmp_path: Path) -> None:
    class NoMap(FakeDbt):
        def _parse(self, project: Path) -> Completed:
            return Completed(0, "", "")

    project = _project(tmp_path)

    refusal = _refusal(project, NoMap(), _env(tmp_path))

    assert refusal.key == "setup.fail.parse.no_manifest"
    said = copy.text("setup.fail.parse.no_manifest", path="target/manifest.json")
    assert str(refusal) == f"{project}: {said}"


def test_load_context_shows_a_timeout_as_its_setup_text(tmp_path: Path) -> None:
    class Slow(FakeDbt):
        def _parse(self, project: Path) -> Completed:
            raise CommandTimeoutError(minutes="10")

    refusal = _refusal(_project(tmp_path), Slow(), _env(tmp_path))

    assert refusal.key == "run.fail.timeout"


def test_load_context_shows_a_dbt_that_cannot_start(tmp_path: Path) -> None:
    class Gone(FakeDbt):
        def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
            raise FileNotFoundError(args[0])

    refusal = _refusal(_project(tmp_path), Gone(), _env(tmp_path))

    assert refusal.key == "setup.fail.dbt_missing"
