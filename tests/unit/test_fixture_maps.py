"""Each committed project map describes the files of its fixture project.

The engine tests and the fake dbt read `tests/fixtures/manifests/<name>.json`
in place of a real `dbt parse` of `tests/fixtures/projects/<name>`. A fixture
edit without a new map would make those tests read a project that is not on
disk. This test fails on that edit: the models of the map must be exactly the
model `.sql` files of the project, and the sources of the map must be exactly
the source tables that its YAML files declare.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

FIXTURES = Path(__file__).parents[1] / "fixtures"
PROJECTS = FIXTURES / "projects"
MANIFESTS = FIXTURES / "manifests"
NOT_PROPERTIES = {"dbt_project.yml", "profiles.yml", "packages.yml", "dependencies.yml"}

MAPS = sorted(path.stem for path in MANIFESTS.glob("*.json"))


def _project_file(project: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((project / "dbt_project.yml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), project
    return loaded


def _model_files(project: Path) -> set[str]:
    model_paths = _project_file(project).get("model-paths", ["models"])
    return {
        path.relative_to(project).as_posix()
        for folder in model_paths
        for path in (project / folder).rglob("*.sql")
    }


def _declared_sources(project: Path) -> set[tuple[str, str]]:
    declared: set[tuple[str, str]] = set()
    for path in project.rglob("*.yml"):
        if path.name in NOT_PROPERTIES or "target" in path.relative_to(project).parts:
            continue
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for source in loaded.get("sources", []):
            declared.update((source["name"], table["name"]) for table in source["tables"])
    return declared


def _map(name: str) -> dict[str, Any]:
    return json.loads((MANIFESTS / f"{name}.json").read_text(encoding="utf-8"))


def _models_in_map(name: str) -> set[str]:
    manifest = _map(name)
    own = manifest["metadata"]["project_name"]
    return {
        node["original_file_path"]
        for node in manifest["nodes"].values()
        if node["resource_type"] == "model" and node["package_name"] == own
    }


def test_every_fixture_project_with_a_dbt_project_file_has_a_map() -> None:
    projects = sorted(p.name for p in PROJECTS.iterdir() if (p / "dbt_project.yml").is_file())
    assert projects == MAPS


@pytest.mark.parametrize("name", MAPS)
def test_the_models_of_the_map_are_the_model_files_of_the_project(name: str) -> None:
    assert _models_in_map(name) == _model_files(PROJECTS / name)


@pytest.mark.parametrize("name", MAPS)
def test_the_sources_of_the_map_are_the_sources_the_project_declares(name: str) -> None:
    manifest = _map(name)
    own = manifest["metadata"]["project_name"]
    in_map = {
        (source["source_name"], source["name"])
        for source in manifest["sources"].values()
        if source["package_name"] == own
    }
    assert in_map == _declared_sources(PROJECTS / name)


def test_a_model_file_that_the_map_does_not_list_fails_the_check(tmp_path: Path) -> None:
    """The check can fail: one more model file is a difference."""
    project = tmp_path / "jaffle_shop"
    shutil.copytree(PROJECTS / "jaffle_shop", project)
    (project / "models" / "extra.sql").write_text("select 1 as id\n", encoding="utf-8")
    assert _model_files(project) - _models_in_map("jaffle_shop") == {"models/extra.sql"}
