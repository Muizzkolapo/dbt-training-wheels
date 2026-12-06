from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from dbtw.core import copy, projectmap
from dbtw.core.projectmap import (
    KNOWN_SCHEMAS,
    UnknownManifestSchemaError,
    chain_to_exposure,
    is_stale,
    load_map,
)

_V11 = "https://schemas.getdbt.com/dbt/manifest/v11.json"


def _edit(manifest: Path, tmp_path: Path, change: Any) -> Path:
    data = json.loads(manifest.read_text())
    change(data)
    out = tmp_path / "edited_manifest.json"
    out.write_text(json.dumps(data))
    return out


def _kinds(project_map: Any, kind: str) -> list[Any]:
    return [n for n in project_map.nodes.values() if n.kind == kind]


def test_known_schemas_holds_v12() -> None:
    assert KNOWN_SCHEMAS == frozenset({"https://schemas.getdbt.com/dbt/manifest/v12.json"})


def test_load_map_counts(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    assert m.project_name == "guide_shop"
    assert len(_kinds(m, "model")) == 4
    assert len(_kinds(m, "source")) == 2
    assert len(_kinds(m, "seed")) == 1
    assert len(_kinds(m, "exposure")) == 1
    assert len(_kinds(m, "test")) == 8
    assert m.readme is not None and "A small dbt project" in m.readme
    assert m.parsed_at == guide_manifest.stat().st_mtime


def test_node_fields(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    fct = m.nodes["model.guide_shop.fct_orders"]
    assert fct.path == "models/marts/marketing/fct_orders.sql"
    assert fct.folder == "models/marts/marketing"
    assert fct.materialized == "table"
    assert [c.name for c in fct.columns] == ["order_id"]
    assert fct.columns[0].description == "The key of the order."
    assert fct.parents == (
        "model.guide_shop.stg_shop__customers",
        "model.guide_shop.stg_shop__orders",
    )
    assert "exposure.guide_shop.marketing_dashboard" in fct.children
    source = next(n for n in _kinds(m, "source") if n.name == "orders")
    assert source.path is None and source.folder is None


def test_test_nodes_keep_what_the_test_checks(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    test = m.nodes["test.guide_shop.not_null_fct_orders_order_id.4e687af8d0"]
    assert test.test_name == "not_null"
    assert test.test_namespace is None
    assert test.test_column == "order_id"
    assert test.attached_to == "model.guide_shop.fct_orders"
    fct = m.nodes["model.guide_shop.fct_orders"]
    assert (fct.test_name, fct.test_namespace, fct.test_column, fct.attached_to) == (
        None,
        None,
        None,
        None,
    )


def test_test_node_reads_the_namespace_of_a_package_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def package_test(data: dict[str, Any]) -> None:
        node = data["nodes"]["test.guide_shop.unique_fct_orders_order_id.523ddb6ce5"]
        node["test_metadata"] = {"name": "unique_combination_of_columns", "namespace": "dbt_utils"}
        node["column_name"] = None

    m = load_map(guide_project, _edit(guide_manifest, tmp_path, package_test))
    test = m.nodes["test.guide_shop.unique_fct_orders_order_id.523ddb6ce5"]
    assert (test.test_name, test.test_namespace, test.test_column) == (
        "unique_combination_of_columns",
        "dbt_utils",
        None,
    )


def test_folders_one_per_directory_sorted(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    assert [f.path for f in m.folders] == [
        "models/marts/marketing",
        "models/staging/shop",
        "seeds",
    ]
    marketing = m.folders[0]
    assert marketing.materialized == "table"
    assert marketing.models == (
        "model.guide_shop.dim_customers",
        "model.guide_shop.fct_orders",
    )


def test_folder_prefixes(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> None:
    """The prefix shows only when every model of a folder has it, and two or more models do."""

    def add(data: dict[str, Any]) -> None:
        base = data["nodes"]["model.guide_shop.fct_orders"]
        for folder, name in [
            ("intermediate", "int_orders"),
            ("intermediate", "int_customers"),
            ("mixed", "int_orders_mixed"),
            ("mixed", "orders"),
            ("single", "int_alone"),
        ]:
            data["nodes"][f"model.guide_shop.{name}"] = {
                **base,
                "name": name,
                "unique_id": f"model.guide_shop.{name}",
                "original_file_path": f"models/{folder}/{name}.sql",
            }

    m = load_map(guide_project, _edit(guide_manifest, tmp_path, add))
    prefixes = {f.path: f.prefix for f in m.folders}
    statuses = {f.path: f.prefix_status for f in m.folders}
    assert statuses == {
        "models/intermediate": "shared",
        "models/marts/marketing": "none",
        "models/mixed": "none",
        "models/single": "too_few",
        "models/staging/shop": "shared",
        "seeds": "none",
    }
    assert prefixes == {
        "models/intermediate": "int_",
        "models/marts/marketing": None,  # dim_ and fct_
        "models/mixed": None,  # one model has no prefix
        "models/single": None,  # one model is not enough
        "models/staging/shop": "stg_",
        "seeds": None,  # no model
    }


def test_folder_purposes(guide_project: Path, guide_manifest: Path) -> None:
    purposes = {f.path: f.purpose for f in load_map(guide_project, guide_manifest).folders}
    assert purposes["models/staging/shop"] == "One clean copy of each raw table."
    assert purposes["models/marts/marketing"] == "Tables that the marketing dashboards read."
    assert purposes["seeds"] == "Short fixed lists that change rarely."


def test_folder_without_purpose_is_none(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def add(data: dict[str, Any]) -> None:
        base = data["nodes"]["model.guide_shop.fct_orders"]
        data["nodes"]["model.guide_shop.lonely"] = {
            **base,
            "name": "lonely",
            "unique_id": "model.guide_shop.lonely",
            "original_file_path": "models/intermediate/lonely.sql",
        }

    manifest = _edit(guide_manifest, tmp_path, add)
    purposes = {f.path: f.purpose for f in load_map(guide_project, manifest).folders}
    assert purposes["models/intermediate"] is None


def test_seed_purpose_prefers_dbt_project_over_readme(
    guide_project: Path, guide_manifest: Path
) -> None:
    project = guide_project / "dbt_project.yml"
    project.write_text(
        project.read_text() + "\nseeds:\n  guide_shop:\n    +meta:\n      description: From yml.\n"
    )
    purposes = {f.path: f.purpose for f in load_map(guide_project, guide_manifest).folders}
    assert purposes["seeds"] == "From yml."


_PLAIN_META = """name: guide_shop
version: "1.0.0"
config-version: 2
profile: guide_shop

models:
  guide_shop:
    staging:
      meta:
        description: "Plain meta of staging."
    marts:
      +meta:
        description: "Plus meta of marts."
      marketing:
        meta:
          description: "Plain meta of marketing."
        +meta:
          description: "Plus meta of marketing."
"""


def test_folder_purpose_reads_plain_meta(guide_project: Path, guide_manifest: Path) -> None:
    (guide_project / "dbt_project.yml").write_text(_PLAIN_META)
    purposes = {f.path: f.purpose for f in load_map(guide_project, guide_manifest).folders}
    assert purposes["models/staging/shop"] == "Plain meta of staging."


def test_plus_meta_wins_over_plain_meta_at_one_level(
    guide_project: Path, guide_manifest: Path
) -> None:
    (guide_project / "dbt_project.yml").write_text(_PLAIN_META)
    purposes = {f.path: f.purpose for f in load_map(guide_project, guide_manifest).folders}
    assert purposes["models/marts/marketing"] == "Plus meta of marketing."


def test_plain_meta_of_the_nearest_level_wins_over_plus_meta_of_a_parent(
    guide_project: Path, guide_manifest: Path
) -> None:
    text = _PLAIN_META.replace(
        '        +meta:\n          description: "Plus meta of marketing."\n', ""
    )
    assert "Plus meta of marketing" not in text
    (guide_project / "dbt_project.yml").write_text(text)
    purposes = {f.path: f.purpose for f in load_map(guide_project, guide_manifest).folders}
    assert purposes["models/marts/marketing"] == "Plain meta of marketing."


def test_unknown_schema_refused(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> None:
    manifest = _edit(
        guide_manifest, tmp_path, lambda d: d["metadata"].update(dbt_schema_version=_V11)
    )
    with pytest.raises(UnknownManifestSchemaError) as raised:
        load_map(guide_project, manifest)
    assert str(raised.value) == copy.text("map.fail.schema", version=_V11)


def test_is_stale_after_model_edit(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    for path in guide_project.rglob("*"):
        if path.is_file():
            os.utime(path, (m.parsed_at - 100, m.parsed_at - 100))
    assert is_stale(m) is False
    model = guide_project / "models/marts/marketing/fct_orders.sql"
    os.utime(model, (m.parsed_at + 10, m.parsed_at + 10))
    assert is_stale(m) is True


def test_is_stale_after_dbt_project_edit(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    for path in guide_project.rglob("*"):
        if path.is_file():
            os.utime(path, (m.parsed_at - 100, m.parsed_at - 100))
    os.utime(guide_project / "dbt_project.yml", (m.parsed_at + 10, m.parsed_at + 10))
    assert is_stale(m) is True


def test_is_stale_ignores_readme(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    for path in guide_project.rglob("*"):
        if path.is_file():
            os.utime(path, (m.parsed_at - 100, m.parsed_at - 100))
    os.utime(guide_project / "README.md", (m.parsed_at + 10, m.parsed_at + 10))
    assert is_stale(m) is False


def _moved(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Path:
    """Move models/ to transform/ and seeds/ to data/, in the files and in the map.

    Return the edited manifest. dbt_project.yml names the two new paths.
    """
    (guide_project / "models").rename(guide_project / "transform")
    (guide_project / "seeds").rename(guide_project / "data")
    project = guide_project / "dbt_project.yml"
    text = project.read_text()
    text = text.replace('model-paths: ["models"]', 'model-paths: ["transform"]')
    text = text.replace('seed-paths: ["seeds"]', 'seed-paths: ["data"]')
    project.write_text(text + "\nseeds:\n  guide_shop:\n    +meta:\n      description: From yml.\n")

    def move(data: dict[str, Any]) -> None:
        for node in data["nodes"].values():
            for key in ("original_file_path", "path"):
                value = node.get(key) or ""
                if value.startswith("models/"):
                    node[key] = "transform/" + value[len("models/") :]
                elif value.startswith("seeds/"):
                    node[key] = "data/" + value[len("seeds/") :]

    return _edit(guide_manifest, tmp_path, move)


def _all_old(project_map: Any, root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (project_map.parsed_at - 100, project_map.parsed_at - 100))


def test_folder_purposes_under_a_custom_model_path(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    m = load_map(guide_project, _moved(guide_project, guide_manifest, tmp_path))
    purposes = {f.path: f.purpose for f in m.folders}
    assert purposes == {
        "data": "From yml.",
        "transform/marts/marketing": "Tables that the marketing dashboards read.",
        "transform/staging/shop": "One clean copy of each raw table.",
    }


def test_is_stale_watches_the_custom_model_and_seed_paths(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    m = load_map(guide_project, _moved(guide_project, guide_manifest, tmp_path))
    for changed in ("transform/marts/marketing/fct_orders.sql", "data/country_codes.csv"):
        _all_old(m, guide_project)
        assert is_stale(m) is False
        os.utime(guide_project / changed, (m.parsed_at + 10, m.parsed_at + 10))
        assert is_stale(m) is True, changed


def test_is_stale_ignores_a_models_folder_that_is_not_a_model_path(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    m = load_map(guide_project, _moved(guide_project, guide_manifest, tmp_path))
    old_models = guide_project / "models"
    old_models.mkdir()
    (old_models / "notes.sql").write_text("select 1\n")
    _all_old(m, guide_project)
    os.utime(old_models / "notes.sql", (m.parsed_at + 10, m.parsed_at + 10))
    assert is_stale(m) is False


def test_paths_default_to_models_seeds_snapshots_and_macros(
    guide_project: Path, guide_manifest: Path
) -> None:
    project = guide_project / "dbt_project.yml"
    text = project.read_text()
    text = text.replace('model-paths: ["models"]\n', "").replace('seed-paths: ["seeds"]\n', "")
    assert "-paths" not in text
    project.write_text(text)
    m = load_map(guide_project, guide_manifest)
    assert m.paths == projectmap.ProjectPaths(
        models=("models",),
        seeds=("seeds",),
        snapshots=("snapshots",),
        macros=("macros",),
        tests=("tests",),
        analyses=("analyses",),
        outputs=("target", "logs", "dbt_packages"),
    )
    purposes = {f.path: f.purpose for f in m.folders}
    assert purposes["models/staging/shop"] == "One clean copy of each raw table."
    (guide_project / "macros").mkdir()
    (guide_project / "macros" / "m.sql").write_text("{% macro m() %}1{% endmacro %}\n")
    _all_old(m, guide_project)
    os.utime(guide_project / "macros" / "m.sql", (m.parsed_at + 10, m.parsed_at + 10))
    assert is_stale(m) is True


def test_paths_read_each_list_from_dbt_project(guide_project: Path, guide_manifest: Path) -> None:
    project = guide_project / "dbt_project.yml"
    project.write_text(
        project.read_text()
        + 'snapshot-paths: ["snaps", "more_snaps/"]\nmacro-paths: ["./macros_a"]\n'
    )
    m = load_map(guide_project, guide_manifest)
    assert m.paths == projectmap.ProjectPaths(
        models=("models",),
        seeds=("seeds",),
        snapshots=("snaps", "more_snaps"),
        macros=("macros_a",),
        tests=("tests",),
        analyses=("analyses",),
        outputs=("target", "logs", "dbt_packages"),
    )


def test_tests_of_node_returns_the_two_tests_of_a_model(
    guide_project: Path, guide_manifest: Path
) -> None:
    m = load_map(guide_project, guide_manifest)
    found = projectmap.tests_on(m, "model.guide_shop.fct_orders")
    assert len(found) == 2
    assert {n.kind for n in found} == {"test"}
    assert projectmap.tests_on(m, "seed.guide_shop.country_codes") == ()


def test_chain_to_exposure(guide_project: Path, guide_manifest: Path) -> None:
    m = load_map(guide_project, guide_manifest)
    assert [n.name for n in chain_to_exposure(m)] == [
        "customers",
        "stg_shop__customers",
        "fct_orders",
        "marketing_dashboard",
    ]


def test_chain_without_exposure_ends_at_leaf_model(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def drop(data: dict[str, Any]) -> None:
        data["exposures"] = {}
        data["parent_map"].pop("exposure.guide_shop.marketing_dashboard")
        data["child_map"].pop("exposure.guide_shop.marketing_dashboard", None)
        for kids in data["child_map"].values():
            if "exposure.guide_shop.marketing_dashboard" in kids:
                kids.remove("exposure.guide_shop.marketing_dashboard")

    m = load_map(guide_project, _edit(guide_manifest, tmp_path, drop))
    chain = chain_to_exposure(m)
    assert chain[-1].name == "dim_customers"
    assert chain[-1].kind == "model"
    assert chain[0].kind == "source"


def test_owner_from_meta_and_exposure(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def own(data: dict[str, Any]) -> None:
        data["nodes"]["model.guide_shop.fct_orders"]["meta"] = {"owner": "Dana"}

    m = load_map(guide_project, _edit(guide_manifest, tmp_path, own))
    assert m.nodes["model.guide_shop.fct_orders"].owner == "Dana"
    assert m.nodes["exposure.guide_shop.marketing_dashboard"].owner == "Marketing analytics"
    assert m.nodes["model.guide_shop.dim_customers"].owner is None


def _touch_new(project_map: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    os.utime(path, (project_map.parsed_at + 10, project_map.parsed_at + 10))


def _root_models(guide_project: Path, guide_manifest: Path, extra: str = "") -> Any:
    project = guide_project / "dbt_project.yml"
    project.write_text(project.read_text().replace('model-paths: ["models"]', 'model-paths: ["."]'))
    project.write_text(project.read_text() + extra)
    m = load_map(guide_project, guide_manifest)
    _all_old(m, guide_project)
    return m


@pytest.mark.parametrize("output", ["target/run/x.sql", "logs/dbt.log", "dbt_packages/p/m.sql"])
def test_is_stale_ignores_the_output_of_dbt_under_a_root_model_path(
    guide_project: Path, guide_manifest: Path, output: str
) -> None:
    m = _root_models(guide_project, guide_manifest)
    assert is_stale(m) is False
    _touch_new(m, guide_project / output)
    assert is_stale(m) is False


@pytest.mark.parametrize(
    "ignored", [".git/x", ".venv/y", "venv/y", "node_modules/z/a.js", ".idea/w"]
)
def test_is_stale_does_not_look_inside_git_and_environment_folders(
    guide_project: Path, guide_manifest: Path, ignored: str
) -> None:
    m = _root_models(guide_project, guide_manifest)
    _touch_new(m, guide_project / ignored)
    assert is_stale(m) is False
    _touch_new(m, guide_project / "models/marts/marketing/fct_orders.sql")
    assert is_stale(m) is True


def test_is_stale_still_sees_a_model_edit_under_a_root_model_path(
    guide_project: Path, guide_manifest: Path
) -> None:
    m = _root_models(guide_project, guide_manifest)
    _touch_new(m, guide_project / "models/marts/marketing/fct_orders.sql")
    assert is_stale(m) is True


def test_is_stale_ignores_the_folders_that_target_path_and_packages_install_path_name(
    guide_project: Path, guide_manifest: Path
) -> None:
    m = _root_models(
        guide_project, guide_manifest, 'target-path: "build"\npackages-install-path: "deps/pkgs"\n'
    )
    assert m.paths.outputs == ("target", "logs", "dbt_packages", "build", "deps/pkgs")
    for output in ("build/manifest.json", "deps/pkgs/p/m.sql"):
        _touch_new(m, guide_project / output)
        assert is_stale(m) is False, output
    _touch_new(m, guide_project / "deps/other.sql")
    assert is_stale(m) is True


@pytest.mark.parametrize(
    ("changed", "extra"),
    [
        ("tests/t.sql", ""),
        ("analyses/a.sql", ""),
        ("checks/t.sql", 'test-paths: ["checks"]\n'),
        ("looks/a.sql", 'analysis-paths: ["looks"]\n'),
    ],
)
def test_is_stale_watches_the_test_and_analysis_paths(
    guide_project: Path, guide_manifest: Path, changed: str, extra: str
) -> None:
    project = guide_project / "dbt_project.yml"
    project.write_text(project.read_text() + extra)
    m = load_map(guide_project, guide_manifest)
    _all_old(m, guide_project)
    assert is_stale(m) is False
    _touch_new(m, guide_project / changed)
    assert is_stale(m) is True


def test_a_target_path_that_is_not_a_string_is_a_bad_setting(
    guide_project: Path, guide_manifest: Path
) -> None:
    project = guide_project / "dbt_project.yml"
    project.write_text(project.read_text() + "target-path: [a]\n")
    with pytest.raises(projectmap.BadPathsError) as caught:
        load_map(guide_project, guide_manifest)
    assert caught.value.setting == "target-path"


def test_packages_are_the_packages_of_the_macros_in_the_manifest(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    """dbt writes the macros of every installed package into the manifest, and
    `dbt parse` refuses a packages.yml whose packages are not installed. So
    the packages of the macros are the packages that a test can call."""
    assert "dbt_utils" not in load_map(guide_project, guide_manifest).packages

    def add_dbt_utils(data: dict[str, Any]) -> None:
        data["macros"]["macro.dbt_utils.test_unique_combination_of_columns"] = {
            "name": "test_unique_combination_of_columns",
            "package_name": "dbt_utils",
        }

    edited = _edit(guide_manifest, tmp_path, add_dbt_utils)
    packages = load_map(guide_project, edited).packages
    assert "dbt_utils" in packages
    assert "dbt" in packages
    assert list(packages) == sorted(set(packages))


def test_a_model_keeps_the_yml_file_that_describes_it(guide_project: Path) -> None:
    """dbt's `patch_path` with "<project>://" taken off (issue #102)."""
    committed = Path(__file__).parents[2] / "fixtures" / "manifests" / "guide_shop.json"
    m = load_map(guide_project, committed)
    fct = m.nodes["model.guide_shop.fct_orders"]
    assert fct.documented_in == "models/marts/marketing/_marketing.yml"
    assert all(node.documented_in is None for node in _kinds(m, "source"))
