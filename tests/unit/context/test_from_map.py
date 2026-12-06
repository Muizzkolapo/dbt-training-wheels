"""`context_from_map` builds the context of a project from dbt's map."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.contexts import context_of, edited_map

from dbtw.core.context.from_map import context_from_map
from dbtw.core.context.types import NotADbtProjectError, ProjectContext
from dbtw.core.projectmap import load_map

FIXTURES = Path(__file__).parents[2] / "fixtures"


def test_nested_config_layer_follows_the_models_dbt_configured(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    finance = next(
        layer for layer in fixture_context("nested_config").layers if layer.name == "finance"
    )
    assert finance.materialization == "table"


def test_unconfigured_layer_is_undetermined_not_the_dbt_default(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("no_conventions")
    root = next(layer for layer in ctx.layers if layer.name == "root")
    assert root.materialization is None
    found = {d.key: d for d in ctx.detections}["layer.models.materialization"]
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


def test_model_paths_and_project_name_come_from_the_map(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("with_sources")
    assert ctx.project_name == "warehouse_proj"
    assert ctx.model_paths == ("models", "extra_models")


def test_vars_are_sorted_by_name(fixture_context: Callable[[str], ProjectContext]) -> None:
    ctx = fixture_context("with_sources")
    assert ctx.vars_declared == (("region", "eu"), ("start_date", "2020-01-01"))


def test_sources_carry_the_file_that_declares_them(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("with_sources")
    assert {(s.source_name, s.table) for s in ctx.existing_sources} == {
        ("raw", "customers"),
        ("raw", "orders"),
    }
    assert all(s.declared_in == "models/staging/sources.yml" for s in ctx.existing_sources)


def test_project_without_sources_declares_none(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    assert fixture_context("no_conventions").existing_sources == ()


def test_an_end_folder_is_the_folder_that_holds_its_models(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    """The end models of nested_config are in models/marts/finance, not in
    models/marts (persona round after S4, finding 5)."""
    ctx = fixture_context("nested_config")
    assert [layer.path for layer in ctx.layers] == ["models/marts/finance"]
    assert ctx.folder_kinds == (("models/marts/finance", "end"),)
    assert {m.layer for m in ctx.existing_models} == {"models/marts/finance"}


def test_mixed_prefixes_are_undetermined(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    det = {d.key: d for d in fixture_context("no_conventions").detections}["layer.models.prefix"]
    assert det.status == "undetermined"
    assert "customers" in det.evidence and "stg_orders" in det.evidence


def test_model_paths_default_is_recorded_when_the_key_is_absent(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text("name: bare\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "a.sql").write_text("select 1 as id")
    manifest = edited_map(tmp_path, "no_conventions", models={"models/a.sql": None})
    ctx = context_of(tmp_path, manifest)
    assert ctx.model_paths == ("models",)
    det = {d.key: d for d in ctx.detections}["project.model_paths"]
    assert det.status == "detected"
    assert "default" in det.evidence


def test_single_model_layer_prefix_is_undetermined(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text("name: solo\nconfig-version: 2\n")
    (tmp_path / "models" / "staging").mkdir(parents=True)
    (tmp_path / "models" / "staging" / "stg_only.sql").write_text("select 1 as id")
    manifest = edited_map(tmp_path, "no_conventions", models={"models/staging/stg_only.sql": None})
    det = {d.key: d for d in context_of(tmp_path, manifest).detections}[
        "layer.models/staging.prefix"
    ]
    assert det.status == "undetermined"
    assert "only one model" in det.evidence


def test_materialization_evidence_names_the_project_files(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    det = {d.key: d for d in fixture_context("nested_config").detections}[
        "layer.models/marts/finance.materialization"
    ]
    assert det.evidence == (
        "from the materialization set in the project files for the models in models/marts/finance"
    )


def _root_materialization(tmp_path: Path, models: dict[str, str | None]):
    (tmp_path / "dbt_project.yml").write_text("name: p\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    for path in models:
        (tmp_path / path).write_text("select 1 as id")
    manifest = edited_map(tmp_path, "no_conventions", models=models)
    ctx = context_of(tmp_path, manifest)
    return {d.key: d for d in ctx.detections}["layer.models.materialization"]


def test_layer_of_unconfigured_models_has_no_one_set_materialization(tmp_path: Path) -> None:
    det = _root_materialization(tmp_path, {"models/a.sql": None, "models/b.sql": None})
    assert (det.status, det.value) == ("undetermined", None)
    assert det.evidence == "the models in models have no one set materialization"


def test_layer_of_mixed_set_materializations_has_no_one_set_materialization(
    tmp_path: Path,
) -> None:
    det = _root_materialization(tmp_path, {"models/a.sql": "table", "models/b.sql": "view"})
    assert (det.status, det.value) == ("undetermined", None)
    assert det.evidence == "the models in models have no one set materialization"


@pytest.mark.parametrize(
    ("models", "unset"),
    [
        ({"models/a.sql": None, "models/b.sql": None}, True),
        ({"models/a.sql": "table", "models/b.sql": None}, False),
        ({"models/a.sql": "table", "models/b.sql": "view"}, False),
    ],
)
def test_a_layer_whose_models_set_no_materialization_is_unset(
    tmp_path: Path, models: dict[str, str | None], unset: bool
) -> None:
    """Issue #102: dbt builds each model of such a layer as a view."""
    (tmp_path / "dbt_project.yml").write_text("name: p\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    for path in models:
        (tmp_path / path).write_text("select 1 as id")
    ctx = context_of(tmp_path, edited_map(tmp_path, "no_conventions", models=models))
    (layer,) = ctx.layers
    assert layer.unset is unset


def test_vars_that_are_not_a_mapping_are_refused(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text("name: p\nvars: foo\n")
    (tmp_path / "models").mkdir()
    manifest = edited_map(tmp_path, "no_conventions")
    with pytest.raises(NotADbtProjectError, match="'vars' key that is not a mapping"):
        context_of(tmp_path, manifest)


def test_a_source_carries_the_schema_and_table_that_dbt_reads(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("jaffle_shop")
    by_table = {s.table: s for s in ctx.existing_sources}
    assert by_table["raw_orders"].source_name == "jaffle_shop"
    assert (by_table["raw_orders"].schema, by_table["raw_orders"].identifier) == (
        "main",
        "raw_orders",
    )
    guide = fixture_context("guide_shop")
    assert {(s.table, s.schema, s.identifier) for s in guide.existing_sources} == {
        ("orders", "shop", "orders"),
        ("customers", "shop", "customers"),
    }


def test_a_source_identifier_that_differs_from_its_table_name_is_kept(tmp_path: Path) -> None:
    import json

    project = tmp_path / "p"
    shutil.copytree(FIXTURES / "projects" / "with_sources", project)
    manifest = json.loads((FIXTURES / "manifests" / "with_sources.json").read_text())
    manifest["sources"]["source.warehouse_proj.raw.orders"]["identifier"] = "ORDERS_V2"
    copy = tmp_path / "m.json"
    copy.write_text(json.dumps(manifest))
    ctx = context_from_map(load_map(project, copy))
    (orders,) = [s for s in ctx.existing_sources if s.table == "orders"]
    assert (orders.schema, orders.identifier) == ("raw", "ORDERS_V2")


def test_a_model_knows_what_it_reads_and_its_code_and_columns(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    models = {m.name: m for m in fixture_context("jaffle_shop").existing_models}
    assert models["stg_orders"].reads_sources == (("jaffle_shop", "raw_orders"),)
    assert models["stg_orders"].reads_models == ()
    assert models["stg_orders"].columns == ()
    assert models["customers"].reads_models == ("stg_customers", "stg_orders")
    assert models["customers"].reads_sources == ()
    assert "{{ ref('stg_customers')" in models["customers"].raw_code
    assert models["stg_customers"].columns == ("id",)


def test_a_seed_a_model_reads_is_neither_a_source_nor_a_model_it_reads(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    for ctx in (fixture_context(n) for n in ("jaffle_shop", "guide_shop", "core_platform")):
        for model in ctx.existing_models:
            assert model.raw_code != ""
            assert list(model.reads_sources) == sorted(model.reads_sources)
            assert list(model.reads_models) == sorted(model.reads_models)


def test_the_context_carries_the_packages_of_the_map(
    fixture_context: Callable[[str], ProjectContext],
) -> None:
    ctx = fixture_context("jaffle_shop")
    assert ctx.packages == ("dbt", "dbt_duckdb")
