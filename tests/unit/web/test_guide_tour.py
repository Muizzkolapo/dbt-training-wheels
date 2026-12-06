"""The tour finds the team's folders by what their models read, never by name."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from tests.contexts import MANIFESTS, PROJECTS, edited_map

from dbtw.core.copy import text
from dbtw.core.projectmap import Node, ProjectMap, load_map
from dbtw.web.guide_tour import tour_data


def _committed(name: str) -> ProjectMap:
    return load_map(PROJECTS / name, MANIFESTS / f"{name}.json")


def _models(data: dict[str, object]) -> list[Node]:
    models = data["models"]
    assert isinstance(models, list)
    assert all(isinstance(m, Node) for m in models)
    return models


def _names(data: dict[str, object]) -> list[str]:
    return [m.name for m in _models(data)]


def _folders(data: dict[str, object]) -> set[str | None]:
    return {m.folder for m in _models(data)}


def test_staging_page_shows_the_clean_up_folder_of_bronze_silver_gold() -> None:
    data, highlight = tour_data("staging", _committed("team_folder_names"), None)
    assert data["folder_paths"] == ["models/bronze"]
    assert _names(data)
    assert all(uid.startswith("model.") for uid in highlight)
    assert _folders(data) == {"models/bronze"}


def test_mart_page_shows_the_end_folder_of_bronze_silver_gold() -> None:
    data, _ = tour_data("mart", _committed("team_folder_names"), None)
    assert data["folder_paths"] == ["models/gold"]
    assert _folders(data) == {"models/gold"}


def test_staging_page_includes_sub_folders_of_the_clean_up_folder() -> None:
    data, _ = tour_data("staging", _committed("guide_shop"), None)
    assert data["folder_paths"] == ["models/staging"]
    assert _folders(data) == {"models/staging/shop"}


def _trap(tmp_path: Path) -> ProjectMap:
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    reads = {
        "orders_clean": ["raw.orders"],
        "items_clean": ["raw.items"],
        "joined": ["orders_clean", "items_clean"],
        "joined_again": ["orders_clean", "items_clean"],
        "report": ["joined", "joined_again"],
    }
    files = [
        "models/marts/orders_clean.sql",
        "models/marts/items_clean.sql",
        "models/staging/joined.sql",
        "models/staging/joined_again.sql",
        "models/intermediate/report.sql",
    ]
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
    return load_map(tmp_path, manifest)


def test_a_folder_named_staging_of_middle_models_is_not_the_staging_page(tmp_path: Path) -> None:
    data, _ = tour_data("staging", _trap(tmp_path), None)
    assert data["folder_paths"] == ["models/marts"]
    assert sorted(_names(data)) == ["items_clean", "orders_clean"]


def test_a_folder_named_marts_of_clean_up_models_is_not_the_mart_page(tmp_path: Path) -> None:
    data, _ = tour_data("mart", _trap(tmp_path), None)
    assert data["folder_paths"] == ["models/intermediate"]
    assert _names(data) == ["report"]


def test_no_folder_of_the_kind_gives_empty_data(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    (tmp_path / "models/a.sql").write_text("select 1 as id")
    manifest = edited_map(tmp_path, "no_conventions", models={"models/a.sql": None})
    data, highlight = tour_data("staging", load_map(tmp_path, manifest), None)
    assert data == {"models": [], "folder_paths": []}
    assert highlight == []


def test_empty_texts_name_the_kind_not_a_folder_name() -> None:
    assert text("page.tour.staging.none") == "This project has no folder of staging models."
    assert text("page.tour.mart.none") == "This project has no folder of mart models."


# ---------------------------------------------------------------- persona round 2


def test_folders_page_names_the_prefixes_of_a_folder_with_several() -> None:
    """R14: the marts folder has `fct_` and `dim_` models, and the rule page
    has a rule about them. "No prefix." was false for that folder."""
    data, _ = tour_data("folders", _committed("guide_shop"), None)
    assert data["several_prefixes"] == {"models/marts/marketing": ["dim_", "fct_"]}


def test_folders_page_does_not_name_prefixes_of_a_folder_with_no_prefix(tmp_path: Path) -> None:
    """Models with no prefix, and a folder with no model, have no prefix to name."""
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    for name in ("orders", "customers"):
        (tmp_path / f"models/{name}.sql").write_text("select 1 as id")
    manifest = edited_map(
        tmp_path, "no_conventions", models={"models/orders.sql": None, "models/customers.sql": None}
    )
    data, _ = tour_data("folders", load_map(tmp_path, manifest), None)
    assert data["several_prefixes"] == {}


def test_folders_page_names_the_prefix_of_a_folder_where_some_models_have_none(
    tmp_path: Path,
) -> None:
    """`fct_orders` beside `orders`: the models do not share a prefix, and
    "No prefix." is false for `fct_orders`."""
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    for name in ("fct_orders", "orders"):
        (tmp_path / f"models/{name}.sql").write_text("select 1 as id")
    manifest = edited_map(
        tmp_path,
        "no_conventions",
        models={"models/fct_orders.sql": None, "models/orders.sql": None},
    )
    data, _ = tour_data("folders", load_map(tmp_path, manifest), None)
    assert data["several_prefixes"] == {"models": ["fct_"]}


def test_the_folders_page_gives_no_usual_meaning_when_no_prefix_has_one(tmp_path: Path) -> None:
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    (tmp_path / "models").mkdir()
    for name in ("agg_orders", "rpt_orders"):
        (tmp_path / f"models/{name}.sql").write_text("select 1 as id")
    manifest = edited_map(
        tmp_path,
        "no_conventions",
        models={"models/agg_orders.sql": None, "models/rpt_orders.sql": None},
    )
    data, _ = tour_data("folders", load_map(tmp_path, manifest), None)
    assert data["several_prefixes"] == {"models": ["agg_", "rpt_"]}
    assert data["usual"] == []


def test_the_several_prefixes_text_names_each_prefix() -> None:
    said = text("page.tour.folders.prefix_several", prefixes="dim_, fct_")
    assert said == "Not the same for each model: dim_, fct_."


def test_data_moves_says_a_model_makes_a_table_or_a_view() -> None:
    """R13: page 4 says that staging models are views. Page 5 said that each
    model makes a new table. Both are true only with "a table or a view"."""
    lead = text("page.tour.data_moves.lead")
    assert "a table or a view" in lead, lead
    assert "new table" not in lead, lead


def test_data_moves_says_that_dbt_loads_a_raw_table_from_a_seed() -> None:
    """jaffle-sl-template (issue #102): the team declares a source on each
    seed table. The page said "Another tool loads the raw table"."""
    project_map = _committed("jaffle_shop")
    data, _highlight = tour_data("data_moves", project_map, None)
    assert data["seed"] is None
    chain = data["chain"]
    assert isinstance(chain, tuple) and chain[0].kind == "source"
    source = chain[0]
    assert source.identifier is not None
    seed = dataclasses.replace(
        source,
        unique_id=f"seed.p.{source.identifier}",
        kind="seed",
        name=source.identifier,
        source_name=None,
        identifier=None,
    )
    nodes = {**project_map.nodes, seed.unique_id: seed}
    with_seed = dataclasses.replace(project_map, nodes=nodes)
    data, _highlight = tour_data("data_moves", with_seed, None)
    assert data["seed"] == source.identifier
    lead = text("page.tour.data_moves.lead_seed", seed=source.identifier)
    assert "dbt loads the raw table" in lead and "a table or a view" in lead


def test_no_tour_text_says_that_a_model_makes_only_a_table() -> None:
    from dbtw.core.copy import COPY

    for key, said in COPY.items():
        if key.startswith("page.tour."):
            assert "new table" not in said, key


def test_ref_page_says_which_data_ref_reads_for_a_model_you_did_not_build() -> None:
    """R16: the guide builds with defer (`dbtrun.dbt_command`). A ref() call to
    a model that is not in the schema of the person reads production."""
    said = text("page.tour.ref.defer")
    assert "ref()" in said
    assert re.search(r"\bnot in your\b[^.]*\bschema\b[^.]*\bproduction\b", said), said


def test_the_tour_reads_only_the_models_in_the_default_branch() -> None:
    """tw_campaign_finance (issue #102): the tour counted the new model that
    the person did not commit, while the side bar said "The files in main"."""
    from dbtw.web.guide import Team, _team_map

    project_map = _committed("jaffle_shop")
    paths = {n.path for n in project_map.nodes.values() if n.path is not None}
    (dropped,) = [
        n for n in project_map.nodes.values() if n.kind == "model" and n.name == "customers"
    ]
    team = Team("main", frozenset(paths - {dropped.path}), 0, frozenset())
    shown = _team_map(project_map, team)
    assert dropped.unique_id not in shown.nodes
    assert all(dropped.unique_id not in f.models for f in shown.folders)
    assert all(dropped.unique_id not in (*n.parents, *n.children) for n in shown.nodes.values())
    data, _highlight = tour_data("folders", shown, None)
    assert data["folders"] == shown.folders
    assert _team_map(project_map, None) is project_map
