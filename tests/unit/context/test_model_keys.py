"""The team facts that the join check and the key card read from dbt's map.

`model_keys`: the model columns that a team `unique` test checks. A join on
such a column finds at most one row of the model (persona round after S4,
finding 8). `key_rule_folders`: the folders where team rule 2 shows, so the
key card can say that "I do not know" leaves a model with no key test there
(persona round 6, X4).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.contexts import MANIFESTS, PROJECTS, context_of


def _without_tests_on(tmp_path: Path, model: str) -> Path:
    """The committed map of guide_shop, with no test on the model `model`."""
    manifest: dict[str, Any] = json.loads((MANIFESTS / "guide_shop.json").read_text("utf-8"))
    target = f"model.guide_shop.{model}"
    for uid in [u for u, n in manifest["nodes"].items() if n.get("attached_node") == target]:
        del manifest["nodes"][uid]
        manifest["parent_map"].pop(uid, None)
        manifest["child_map"].pop(uid, None)
        for children in manifest["child_map"].values():
            if uid in children:
                children.remove(uid)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_the_unique_tests_of_the_team_models_are_model_keys() -> None:
    ctx = context_of(PROJECTS / "guide_shop", MANIFESTS / "guide_shop.json")
    # not_null is on the same columns, and says nothing about repeated values.
    assert ctx.model_keys == (
        ("dim_customers", "customer_id"),
        ("fct_orders", "order_id"),
        ("stg_shop__customers", "customer_id"),
        ("stg_shop__orders", "order_id"),
    )


def test_the_key_rule_shows_in_the_folder_of_the_tested_end_models() -> None:
    ctx = context_of(PROJECTS / "guide_shop", MANIFESTS / "guide_shop.json")
    # fct_orders and dim_customers both have a key test: 2 of 2 models.
    assert ctx.key_rule_folders == ("models/marts/marketing",)


def test_with_one_of_two_end_models_tested_the_key_rule_does_not_show(tmp_path: Path) -> None:
    ctx = context_of(PROJECTS / "guide_shop", _without_tests_on(tmp_path, "dim_customers"))
    # 1 of 2 is below the 80% of spec 6.7.2.
    assert ctx.key_rule_folders == ()
    assert ("dim_customers", "customer_id") not in ctx.model_keys
    assert ("fct_orders", "order_id") in ctx.model_keys
