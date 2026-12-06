"""The kind of each team folder comes from what its models read, never from its name.

Spec 6.6.1 and 14.2: a clean-up folder holds models that read one source and
no model, a middle folder holds models that read models and that models read,
and every other folder is an end folder. "Most" is more than half.
"""

from __future__ import annotations

from pathlib import Path

from tests.contexts import committed_context, context_of, edited_map

from dbtw.core.context.types import ProjectContext


def _kinds(ctx: ProjectContext) -> dict[str, str]:
    return dict(ctx.folder_kinds)


def test_three_layers_has_one_folder_of_each_kind() -> None:
    assert _kinds(committed_context("three_layers")) == {
        "models/intermediate": "middle",
        "models/marts": "end",
        "models/staging": "clean_up",
    }


def test_renamed_folders_keep_the_kinds_of_their_models() -> None:
    """The same project with its folders named bronze, silver and gold."""
    assert _kinds(committed_context("team_folder_names")) == {
        "models/bronze": "clean_up",
        "models/gold": "end",
        "models/silver": "middle",
    }


def test_models_at_the_model_path_root_are_a_folder_too() -> None:
    assert _kinds(committed_context("jaffle_shop")) == {
        "models": "end",
        "models/staging": "clean_up",
    }


def test_a_folder_of_models_that_read_nothing_is_an_end_folder() -> None:
    assert _kinds(committed_context("no_conventions")) == {"models": "end"}


def test_a_folder_of_models_that_read_one_source_is_a_clean_up_folder_whatever_its_name() -> None:
    """core_platform keeps a model that reads one source in a folder called marts."""
    assert _kinds(committed_context("core_platform")) == {"models/marts": "clean_up"}


def test_clean_up_sources_name_the_folder_that_holds_each_clean_up_model() -> None:
    assert committed_context("jaffle_shop").clean_up_sources == (("models/staging", "jaffle_shop"),)
    # guide_shop keeps its clean-up models in one sub-folder per source.
    assert committed_context("guide_shop").clean_up_sources == (("models/staging/shop", "shop"),)
    assert committed_context("no_conventions").clean_up_sources == ()


def _project(tmp_path: Path, reads: dict[str, list[str]], files: list[str]) -> ProjectContext:
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("select 1 as id")
    manifest = edited_map(
        tmp_path,
        "no_conventions",
        models={path: None for path in files},
        sources=[("models/sources.yml", "raw", "orders"), ("models/sources.yml", "raw", "items")],
        reads=reads,
    )
    return context_of(tmp_path, manifest)


def test_folder_names_of_the_old_roles_do_not_decide_the_kind(tmp_path: Path) -> None:
    """A folder called staging whose models join two models is not a clean-up
    folder, and a folder called marts whose models read one source is."""
    ctx = _project(
        tmp_path,
        reads={
            "orders_clean": ["raw.orders"],
            "items_clean": ["raw.items"],
            "joined": ["orders_clean", "items_clean"],
            "joined_again": ["orders_clean", "items_clean"],
            "report": ["joined", "joined_again"],
        },
        files=[
            "models/marts/orders_clean.sql",
            "models/marts/items_clean.sql",
            "models/staging/joined.sql",
            "models/staging/joined_again.sql",
            "models/intermediate/report.sql",
        ],
    )
    assert _kinds(ctx) == {
        "models/intermediate": "end",
        "models/marts": "clean_up",
        "models/staging": "middle",
    }


def test_a_folder_where_only_half_the_models_clean_up_is_not_a_clean_up_folder(
    tmp_path: Path,
) -> None:
    """More than half, not half: one clean-up model of two is not most."""
    ctx = _project(
        tmp_path,
        reads={"orders_clean": ["raw.orders"]},
        files=["models/mixed/orders_clean.sql", "models/mixed/other.sql"],
    )
    assert _kinds(ctx) == {"models/mixed": "end"}


def test_a_model_that_reads_two_sources_is_not_a_clean_up_model(tmp_path: Path) -> None:
    ctx = _project(
        tmp_path,
        reads={"both": ["raw.orders", "raw.items"]},
        files=["models/raw_joins/both.sql"],
    )
    assert _kinds(ctx) == {"models/raw_joins": "end"}
    assert ctx.clean_up_sources == ()


def test_a_middle_model_must_also_be_read_by_a_model(tmp_path: Path) -> None:
    """Models that read models and that no model reads are end models."""
    ctx = _project(
        tmp_path,
        reads={"a": ["raw.orders"], "b": ["a"], "c": ["a"]},
        files=["models/clean/a.sql", "models/leaves/b.sql", "models/leaves/c.sql"],
    )
    assert _kinds(ctx) == {"models/clean": "clean_up", "models/leaves": "end"}


def test_two_model_paths_with_one_folder_name_are_two_folders(tmp_path: Path) -> None:
    """A layer is its path. `models/staging` and `other/staging` are two
    folders, and so are the roots of the two model-paths."""
    (tmp_path / "dbt_project.yml").write_text(
        'name: named\nconfig-version: 2\nmodel-paths: ["models", "other"]\n'
    )
    files = [
        "models/staging/stg_a.sql",
        "other/staging/stg_b.sql",
        "other/stg_c.sql",
        "models/report.sql",
    ]
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("select 1 as id")
    manifest = edited_map(
        tmp_path,
        "no_conventions",
        models={path: None for path in files},
        sources=[
            ("models/s.yml", "a", "t"),
            ("models/s.yml", "b", "t"),
            ("models/s.yml", "c", "t"),
        ],
        reads={"stg_a": ["a.t"], "stg_b": ["b.t"], "stg_c": ["c.t"], "report": ["stg_a"]},
    )
    ctx = context_of(tmp_path, manifest)

    assert sorted(layer.path for layer in ctx.layers) == [
        "models",
        "models/staging",
        "other",
        "other/staging",
    ]
    assert _kinds(ctx) == {
        "models": "end",
        "models/staging": "clean_up",
        "other": "clean_up",
        "other/staging": "clean_up",
    }
    assert ctx.clean_up_sources == (
        ("models/staging", "a"),
        ("other", "c"),
        ("other/staging", "b"),
    )
    assert {m.name: m.layer for m in ctx.existing_models}["stg_b"] == "other/staging"
    keys = {d.key for d in ctx.detections}
    assert {"layer.models/staging.prefix", "layer.other/staging.prefix"} <= keys


def test_a_folder_of_models_that_each_clean_one_seed_is_a_clean_up_folder(tmp_path: Path) -> None:
    """Issue #101 (tw_campaign_finance). A team that loads its raw data with
    dbt seed cleans each seed in a stg_ model. The tour said "This project has
    no folder of staging models" and listed the stg_ models as mart models."""
    import json

    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    files = ["models/staging/stg_a.sql", "models/staging/stg_b.sql", "models/marts/report.sql"]
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("select 1 as id")
    written = edited_map(
        tmp_path,
        "no_conventions",
        models={path: None for path in files},
        reads={"report": ["stg_a", "stg_b"]},
    )
    manifest = json.loads(written.read_text(encoding="utf-8"))
    for seed, reader in (("a", "stg_a"), ("b", "stg_b")):
        seed_id, reader_id = f"seed.named.{seed}", f"model.named.{reader}"
        node = dict(manifest["nodes"][reader_id])
        node.update(
            unique_id=seed_id,
            resource_type="seed",
            name=seed,
            original_file_path=f"seeds/{seed}.csv",
            raw_code="",
        )
        manifest["nodes"][seed_id] = node
        manifest["parent_map"][seed_id] = []
        manifest["child_map"][seed_id] = [reader_id]
        manifest["parent_map"][reader_id].append(seed_id)
    written.write_text(json.dumps(manifest), encoding="utf-8")
    ctx = context_of(tmp_path, written)
    assert _kinds(ctx) == {"models/marts": "end", "models/staging": "clean_up"}
    assert ctx.clean_up_sources == ()
