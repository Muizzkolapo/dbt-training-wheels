from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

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
    assert Rule("key_tests", "models/marts/marketing", 2, 2, "data test") in rules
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


def _short_name(name: str) -> str:
    """The name dbt gives a generic test whose full name has 64 or more characters."""
    return f"{name[:30]}_{hashlib.md5(name.encode()).hexdigest()}"


def _combination_test(model: str, namespace: str | None) -> dict[str, Any]:
    """A `unique_combination_of_columns` test on `model`, as dbt writes it in the manifest."""
    name = _short_name(f"dbt_utils_unique_combination_of_columns_{model}_order_id__line_number")
    return {
        "resource_type": "test",
        "raw_code": "",
        "name": name,
        "original_file_path": "models/marts/marketing/_marketing.yml",
        "config": {"materialized": "test"},
        "description": "",
        "columns": {},
        "meta": {},
        "test_metadata": {
            "name": "unique_combination_of_columns",
            "kwargs": {"combination_of_columns": ["order_id", "line_number"]},
            "namespace": namespace,
        },
        "column_name": None,
        "attached_node": f"model.guide_shop.{model}",
    }


def _replace_order_id_tests(data: dict[str, Any], test: dict[str, Any]) -> None:
    """Remove the unique and not_null tests of fct_orders, and add `test` in their place."""
    for uid in [u for u in data["nodes"] if "_fct_orders_order_id" in u]:
        del data["nodes"][uid]
    child_map = data["child_map"]["model.guide_shop.fct_orders"]
    child_map[:] = [c for c in child_map if c in data["nodes"]]
    uid = f"test.guide_shop.{test['name']}.abc"
    data["nodes"][uid] = test
    child_map.append(uid)


def test_combination_test_with_a_shortened_name_counts_as_key_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    test = _combination_test("fct_orders", "dbt_utils")
    assert test["name"].startswith("dbt_utils_unique_combination_o_")
    manifest = _edited(guide_manifest, tmp_path, lambda d: _replace_order_id_tests(d, test))
    rules = detect_rules(load_map(guide_project, manifest))
    assert Rule("key_tests", "models/marts/marketing", 2, 2, "data test") in rules


def test_combination_test_from_another_package_is_not_a_key_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    test = _combination_test("fct_orders", "other_package")
    manifest = _edited(guide_manifest, tmp_path, lambda d: _replace_order_id_tests(d, test))
    rules = detect_rules(load_map(guide_project, manifest))
    assert not [r for r in rules if r.kind == "key_tests"]  # 1 of 2 is below 80%


def test_key_tests_of_a_model_with_a_long_name_count(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    long = "fct_orders_of_every_marketing_channel_and_every_region"

    def rename(data: dict[str, Any]) -> None:
        data["nodes"]["model.guide_shop.fct_orders"]["name"] = long
        for uid, node in data["nodes"].items():
            if "_fct_orders_order_id" in uid:
                kind = node["test_metadata"]["name"]
                node["name"] = _short_name(f"{kind}_{long}_order_id")

    manifest = _edited(guide_manifest, tmp_path, rename)
    project_map = load_map(guide_project, manifest)
    names = [n.name for n in project_map.nodes.values() if n.kind == "test"]
    assert not any(name.startswith(f"unique_{long}") for name in names)
    rules = detect_rules(project_map)
    assert Rule("key_tests", "models/marts/marketing", 2, 2, "data test") in rules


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
                node["column_name"] = "email"
                node["test_metadata"]["kwargs"]["column_name"] = "email"

    manifest = _edited(guide_manifest, tmp_path, split)
    rules = detect_rules(load_map(guide_project, manifest))
    assert not [r for r in rules if r.kind == "key_tests"]


def test_sources_declared_counts_sources_with_a_model_child(
    guide_project: Path, guide_manifest: Path
) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    assert Rule("sources_declared", None, 2, 2, "source()") in rules


def _add_models(data: dict[str, Any], folder: str, kinds: list[str]) -> None:
    """Add one model to `folder` for each materialization in `kinds`, with a description."""
    base = data["nodes"]["model.guide_shop.fct_orders"]
    for index, kind in enumerate(kinds):
        name = f"extra_model_{index}"
        data["nodes"][f"model.guide_shop.{name}"] = {
            **base,
            "name": name,
            "original_file_path": f"{folder}/{name}.sql",
            "config": {**base["config"], "materialized": kind},
        }


def test_fixture_folder_materialization_rule(guide_project: Path, guide_manifest: Path) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    assert Rule("folder_materialization", "models/marts/marketing", 2, 2, "materialized") in rules
    assert Rule("folder_materialization", "models/staging/shop", 2, 2, "materialized") in rules


def test_folder_materialization_with_four_of_five_is_shown(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def five(data: dict[str, Any]) -> None:
        _add_models(data, "models/marts/marketing", ["table", "table", "view"])

    rules = detect_rules(load_map(guide_project, _edited(guide_manifest, tmp_path, five)))
    assert Rule("folder_materialization", "models/marts/marketing", 4, 5, "materialized") in rules


def test_folder_materialization_with_three_of_four_is_hidden(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def four(data: dict[str, Any]) -> None:
        _add_models(data, "models/marts/marketing", ["table", "view"])

    rules = detect_rules(load_map(guide_project, _edited(guide_manifest, tmp_path, four)))
    folders = [r.folder for r in rules if r.kind == "folder_materialization"]
    assert folders == ["models/staging/shop"]


def test_folder_materialization_with_one_of_two_is_hidden(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def mixed(data: dict[str, Any]) -> None:
        data["nodes"]["model.guide_shop.dim_customers"]["config"]["materialized"] = "view"

    manifest = _edited(guide_manifest, tmp_path, mixed)
    rules = detect_rules(load_map(guide_project, manifest))
    folders = [r.folder for r in rules if r.kind == "folder_materialization"]
    assert folders == ["models/staging/shop"]


def test_folder_with_one_model_has_no_materialization_rule(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def one(data: dict[str, Any]) -> None:
        _add_models(data, "models/marts/finance", ["table"])

    rules = detect_rules(load_map(guide_project, _edited(guide_manifest, tmp_path, one)))
    folders = [r.folder for r in rules if r.kind == "folder_materialization"]
    assert "models/marts/finance" not in folders


def test_descriptions_with_four_of_five_is_shown(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    def fifth(data: dict[str, Any]) -> None:
        _add_models(data, "models/marts/finance", ["table"])
        data["nodes"]["model.guide_shop.extra_model_0"]["description"] = ""

    rules = detect_rules(load_map(guide_project, _edited(guide_manifest, tmp_path, fifth)))
    assert Rule("descriptions", None, 4, 5, None) in rules


def test_rules_are_ordered_by_kind_then_folder(guide_project: Path, guide_manifest: Path) -> None:
    rules = detect_rules(load_map(guide_project, guide_manifest))
    order = ["descriptions", "key_tests", "sources_declared", "folder_materialization"]
    keys = [(order.index(r.kind), r.folder or "") for r in rules]
    assert keys == sorted(keys)


def test_a_test_attached_to_another_model_is_not_a_key_test(
    guide_project: Path, guide_manifest: Path, tmp_path: Path
) -> None:
    """A test can depend on a model without testing it, so only `attached_node` counts."""

    def reattach(data: dict[str, Any]) -> None:
        for uid, node in data["nodes"].items():
            if "_fct_orders_order_id" in uid:
                node["attached_node"] = "model.guide_shop.stg_shop__orders"

    manifest = _edited(guide_manifest, tmp_path, reattach)
    rules = detect_rules(load_map(guide_project, manifest))
    assert not [r for r in rules if r.kind == "key_tests"]  # 1 of 2 is below 80%


def test_the_tour_shows_at_most_five_folder_rules_of_a_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """issue #76: spellbook gave 71 tour pages that differ only by folder."""
    from dbtw.core import rules as rules_module

    folder_rules = tuple(
        rules_module.Rule("folder_materialization", f"models/f{i}", 2 + i, 2 + i, "materialized")
        for i in range(8)
    )
    other = rules_module.Rule("descriptions", None, 9, 10, None)
    monkeypatch.setattr(rules_module, "detect_rules", lambda project_map: (other, *folder_rules))
    shown = rules_module.tour_rules(None)  # type: ignore[arg-type]
    assert shown[0] == other
    # The five folders with the most models, in the order of detect_rules.
    assert [r.folder for r in shown[1:]] == [f"models/f{i}" for i in range(3, 8)]
