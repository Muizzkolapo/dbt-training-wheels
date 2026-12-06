"""The folders that the area page offers: where the team keeps the end of each chain (issue #97)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.contexts import edited_map

from dbtw.core.projectmap import load_map
from dbtw.web.guide_add import _end_folders


def _folders(tmp_path: Path, reads: dict[str, list[str]], files: list[str]) -> list[str]:
    (tmp_path / "dbt_project.yml").write_text("name: named\nconfig-version: 2\n")
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("select 1 as id")
    manifest = edited_map(
        tmp_path,
        "no_conventions",
        models={path: None for path in files},
        sources=[("models/sources.yml", "raw", "orders")],
        reads=reads,
    )
    state = SimpleNamespace(project_map=load_map(tmp_path, manifest))
    return _end_folders(state)  # type: ignore[arg-type]


def test_folders_of_models_that_read_nothing_are_not_offered(tmp_path: Path) -> None:
    """SOMA-B2B-SaaS: the event folders read nothing, and the metric folder,
    which most models of it read, holds the cube that ends the chain."""
    files = [
        "models/events/a.sql",
        "models/events/b.sql",
        "models/events/c.sql",
        "models/metrics/m1.sql",
        "models/metrics/m2.sql",
        "models/metrics/cube.sql",
    ]
    reads = {"m1": ["a"], "m2": ["b"], "cube": ["m1", "m2"]}
    assert _folders(tmp_path, reads, files) == ["models/metrics"]


def test_a_project_where_no_model_reads_anything_keeps_its_end_folders(tmp_path: Path) -> None:
    assert _folders(tmp_path, {}, ["models/a.sql", "models/b.sql"]) == ["models"]
