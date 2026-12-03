"""`context_from_map` builds the same context as the old file reader.

The equivalence test is temporary: the file reader goes away in the next task
and takes the test with it. The other tests stay.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from dbtw.core.context import read_project
from dbtw.core.context.from_map import context_from_map
from dbtw.core.context.types import ProjectContext, SourceInfo
from dbtw.core.projectmap import load_map

FIXTURES = Path(__file__).parents[2] / "fixtures"
PROJECTS = (
    "core_platform",
    "jaffle_shop",
    "nested_config",
    "no_conventions",
    "sources_at_root",
    "three_layers",
    "with_sources",
    "guide_shop",
    "sources_outside_models",
)
# Where the map is right and the old reader was not: dbt sets `table` for the
# models of marts/finance, and the models of guide_shop marts/marketing. The
# reader looked at the `marts` folder only: it read the project default `view`
# for nested_config, and no setting for guide_shop.
MAP_IS_RIGHT = {("nested_config", "marts"): "table", ("guide_shop", "marts"): "table"}


def _detections(ctx: ProjectContext) -> list[tuple[str, str, str | None]]:
    return [(d.key, d.status, d.value) for d in ctx.detections]


@pytest.mark.parametrize("name", PROJECTS)
def test_map_context_equals_file_context(
    name: str, fixture_context: Callable[[str], ProjectContext]
) -> None:
    from_map = fixture_context(name)
    from_files = read_project(FIXTURES / "projects" / name)
    corrected = {layer: mat for (proj, layer), mat in MAP_IS_RIGHT.items() if proj == name}
    expected_layers = tuple(
        replace(layer, materialization=corrected.get(layer.name, layer.materialization))
        for layer in from_files.layers
    )
    expected_detections = [
        (key, "detected", corrected[key.split(".")[1]])
        if key.endswith(".materialization") and key.split(".")[1] in corrected
        else (key, status, value)
        for key, status, value in _detections(from_files)
    ]
    assert from_map.project_name == from_files.project_name
    assert from_map.model_paths == from_files.model_paths
    assert from_map.existing_models == from_files.existing_models
    # The map lists sources in a fixed order by file, source and table; the
    # reader listed them in the order of the YAML file.
    assert sorted(from_map.existing_sources, key=_source_key) == sorted(
        from_files.existing_sources, key=_source_key
    )
    assert from_map.vars_declared == from_files.vars_declared
    assert from_map.layers == expected_layers
    assert _detections(from_map) == expected_detections


def _source_key(source: SourceInfo) -> tuple[str, str, str]:
    return (source.declared_in, source.source_name, source.table)


def test_nested_config_layer_follows_the_models_dbt_configured(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    marts = next(
        layer for layer in fixture_context("nested_config").layers if layer.name == "marts"
    )
    assert marts.materialization == "table"


def test_unconfigured_layer_is_undetermined_not_the_dbt_default(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("no_conventions")
    root = next(layer for layer in ctx.layers if layer.name == "root")
    assert root.materialization is None
    found = {d.key: d for d in ctx.detections}["layer.root.materialization"]
    assert (found.status, found.value) == ("undetermined", None)


def test_source_declared_outside_model_folders(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("sources_outside_models")
    assert [(s.source_name, s.table, s.declared_in) for s in ctx.existing_sources] == [
        ("raw", "orders", "seeds/sources.yml")
    ]


def test_vars_nested(fixture_context: Callable[[str], ProjectContext]) -> None:
    ctx = fixture_context("sources_outside_models")
    assert ctx.vars_declared == (
        ("enabled", True),
        (
            "report",
            {"window": {"start": "2020-01-01", "days": [7, 30]}, "regions": ["eu", "us"]},
        ),
    )


def test_project_without_vars_declares_none(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    assert fixture_context("jaffle_shop").vars_declared == ()


def test_models_of_a_package_are_not_the_projects_models(tmp_path: Path) -> None:
    """The manifest lists the nodes of installed packages too."""
    import json

    project = tmp_path / "p"
    shutil.copytree(FIXTURES / "projects" / "three_layers", project)
    manifest = json.loads((FIXTURES / "manifests" / "three_layers.json").read_text())
    own = manifest["nodes"]["model.warehouse_core.stg_orders"]
    manifest["nodes"]["model.some_package.stg_other"] = {
        **own,
        "unique_id": "model.some_package.stg_other",
        "name": "stg_other",
        "package_name": "some_package",
    }
    copy = tmp_path / "m.json"
    copy.write_text(json.dumps(manifest))
    ctx = context_from_map(load_map(project, copy))
    assert sorted(m.name for m in ctx.existing_models) == [
        "fct_orders",
        "int_orders_joined",
        "stg_orders",
    ]
