"""The tour finds the team's folders by what their models read, never by name."""

from __future__ import annotations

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
    assert text("page.tour.staging.none") == "This project has no folder of clean-up models."
    assert text("page.tour.mart.none") == "This project has no folder of end models."
