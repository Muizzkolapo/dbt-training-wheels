from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dbtw.core.projectmap import load_map
from dbtw.core.rules import THRESHOLD, Rule, detect_rules


def _edited(manifest: Path, tmp_path: Path, change: Callable[[dict[str, Any]], None]) -> Path:
    data = json.loads(manifest.read_text())
    change(data)
    out = tmp_path / "edited_manifest.json"
    out.write_text(json.dumps(data))
    return out


def test_threshold_is_eighty_percent() -> None:
    assert THRESHOLD == 0.8


def test_fixture_rules(guide_project: Path, guide_manifest: Path) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    assert Rule("descriptions", None, 4, 4, None) in rules
    assert Rule("key_tests", "models/marts/marketing", 2, 2, "dbt test") in rules
    assert [r.kind for r in rules] == sorted(
        (r.kind for r in rules),
        key=["descriptions", "key_tests", "sources_declared", "folder_materialization"].index,
    )
    assert all(r.followed / r.applies_to >= THRESHOLD for r in rules)


def test_seeds_are_not_counted_as_models(guide_project: Path, guide_manifest: Path) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    assert all(r.applies_to <= 4 for r in rules if r.kind == "descriptions")


def test_rule_below_threshold_is_hidden(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def blank_two(data: dict[str, Any]) -> None:
        for uid in ("model.guide_shop.stg_shop__orders", "model.guide_shop.fct_orders"):
            data["nodes"][uid]["description"] = ""

    manifest = _edited(guide_manifest, tmp_path, blank_two)
    kinds = [r.kind for r in detect_rules(load_map(guide_project, manifest))]
    assert "descriptions" not in kinds
    assert "key_tests" in kinds


def test_whitespace_description_does_not_count(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def blank_one(data: dict[str, Any]) -> None:
        data["nodes"]["model.guide_shop.fct_orders"]["description"] = "   "

    manifest = _edited(guide_manifest, tmp_path, blank_one)
    rules = detect_rules(load_map(guide_project, manifest))
    assert Rule("descriptions", None, 3, 4, None) not in rules  # 75% is below 80%
    assert not [r for r in rules if r.kind == "descriptions"]


def test_combination_test_counts_as_key_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def combine(data: dict[str, Any]) -> None:
        for uid in [u for u in data["nodes"] if "_fct_orders_order_id" in u]:
            del data["nodes"][uid]
        # Drop the child links of fct_orders that point to the removed tests.
        child_map = data["child_map"]["model.guide_shop.fct_orders"]
        child_map[:] = [c for c in child_map if c in data["nodes"]]
        name = "dbt_utils_unique_combination_of_columns_fct_orders_order_id__line"
        uid = f"test.guide_shop.{name}.abc"
        data["nodes"][uid] = {
            **data["nodes"]["test.guide_shop.unique_dim_customers_customer_id.15c9f1e2fd"],
            "name": name,
        }
        child_map.append(uid)

    manifest = _edited(guide_manifest, tmp_path, combine)
    rules = detect_rules(load_map(guide_project, manifest))
    assert Rule("key_tests", "models/marts/marketing", 2, 2, "dbt test") in rules


def test_missing_not_null_is_not_a_key_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def drop_not_null(data: dict[str, Any]) -> None:
        for uid in [u for u in data["nodes"] if "not_null_fct_orders" in u]:
            del data["nodes"][uid]

    manifest = _edited(guide_manifest, tmp_path, drop_not_null)
    rules = detect_rules(load_map(guide_project, manifest))
    assert not [r for r in rules if r.kind == "key_tests"]  # 1 of 2 is below 80%


def test_unique_and_not_null_on_different_columns_is_not_a_key_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def split(data: dict[str, Any]) -> None:
        for uid, node in data["nodes"].items():
            if "not_null_dim_customers" in uid:
                node["name"] = "not_null_dim_customers_email"

    manifest = _edited(guide_manifest, tmp_path, split)
    rules = detect_rules(load_map(guide_project, manifest))
    assert not [r for r in rules if r.kind == "key_tests"]


def test_sources_declared_counts_sources_with_a_model_child(
    guide_project: Path, guide_manifest: Path
) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    assert Rule("sources_declared", None, 2, 2, "source()") in rules


def test_folder_materialization_needs_two_models_with_one_materialization(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def mixed(data: dict[str, Any]) -> None:
        data["nodes"]["model.guide_shop.fct_orders"]["config"]["materialized"] = "table"
        data["nodes"]["model.guide_shop.dim_customers"]["config"]["materialized"] = "view"

    manifest = _edited(guide_manifest, tmp_path, mixed)
    rules = detect_rules(load_map(guide_project, manifest))
    folders = [r.folder for r in rules if r.kind == "folder_materialization"]
    assert "models/marts/marketing" not in folders
    for rule in rules:
        if rule.kind == "folder_materialization":
            assert rule.teaches == "materialized"
            assert rule.followed == rule.applies_to >= 2


def test_rules_are_ordered_by_kind_then_folder(guide_project: Path, guide_manifest: Path) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    order = ["descriptions", "key_tests", "sources_declared", "folder_materialization"]
    keys = [(order.index(r.kind), r.folder or "") for r in rules]
    assert keys == sorted(keys)
