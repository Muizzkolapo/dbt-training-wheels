"""`team_relations`: the table of each team model and seed, in production and in the target.

A person names the production table in a script (`analytics.customers`),
not the table of their own development schema (issues #66, #67).
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.contexts import MANIFESTS, PROJECTS

from dbtw.core.context.from_map import team_relations
from dbtw.core.context.types import TeamRelation
from dbtw.core.projectmap import load_map


def _production(tmp_path: Path) -> Path:
    """The jaffle_shop map as production wrote it: schema `analytics`, and one
    model (`old_report`) that the team removed since then."""
    data = json.loads((MANIFESTS / "jaffle_shop.json").read_text())
    for node in data["nodes"].values():
        if node["resource_type"] == "model":
            node["schema"] = "analytics"
    old = json.loads(json.dumps(data["nodes"]["model.jaffle_shop.customers"]))
    old.update(unique_id="model.jaffle_shop.old_report", name="old_report", alias="old_report")
    old.update(path="old_report.sql", original_file_path="models/old_report.sql")
    data["nodes"]["model.jaffle_shop.old_report"] = old
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data))
    return path


def test_production_and_target_tables_both_name_the_model(tmp_path: Path) -> None:
    project = PROJECTS / "jaffle_shop"
    target = load_map(project, MANIFESTS / "jaffle_shop.json")
    production = load_map(project, _production(tmp_path))

    relations = team_relations(target, production)

    assert TeamRelation("memory", "main", "customers", "model", "customers") in relations
    assert TeamRelation("memory", "analytics", "customers", "model", "customers") in relations


def test_a_model_that_the_team_removed_is_not_a_team_table(tmp_path: Path) -> None:
    project = PROJECTS / "jaffle_shop"
    target = load_map(project, MANIFESTS / "jaffle_shop.json")
    production = load_map(project, _production(tmp_path))

    assert "old_report" not in {r.name for r in team_relations(target, production)}


def test_without_production_the_target_tables_only() -> None:
    target = load_map(PROJECTS / "jaffle_shop", MANIFESTS / "jaffle_shop.json")
    assert {r.schema for r in team_relations(target)} == {"main"}
