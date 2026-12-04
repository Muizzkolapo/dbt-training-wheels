"""The source columns that a team `unique` test checks, from dbt's map.

The key card proposes such a column for a model that reads only that raw
table (persona round after S4, finding 4). dbt records a source test as a
child of the source node, with no `attached_node` (checked with dbt-core
1.12 and dbt-duckdb: `source_unique_shop_orders_id`).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from tests.contexts import MANIFESTS, PROJECTS, context_of

ORDERS = "source.guide_shop.shop.orders"


def _with_source_tests(tmp_path: Path, tests: list[tuple[str, str, str | None]]) -> Path:
    """The committed map of guide_shop, with each (test, column, namespace) on shop.orders."""
    manifest: dict[str, Any] = json.loads((MANIFESTS / "guide_shop.json").read_text("utf-8"))
    template = next(
        node
        for uid, node in manifest["nodes"].items()
        if uid.startswith("test.guide_shop.unique_stg_shop__orders_order_id")
    )
    for name, column, namespace in tests:
        uid = f"test.guide_shop.source_{name}_shop_orders_{column}.0"
        node = copy.deepcopy(template)
        node.update(
            unique_id=uid,
            name=f"source_{name}_shop_orders_{column}",
            column_name=column,
            attached_node=None,
            test_metadata={"name": name, "namespace": namespace, "kwargs": {}},
            depends_on={"macros": [], "nodes": [ORDERS]},
        )
        manifest["nodes"][uid] = node
        manifest["parent_map"][uid] = [ORDERS]
        manifest["child_map"][ORDERS].append(uid)
        manifest["child_map"][uid] = []
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_a_unique_test_on_a_source_column_is_a_source_key(tmp_path: Path) -> None:
    manifest = _with_source_tests(
        tmp_path, [("unique", "id", None), ("not_null", "id", None), ("unique", "x", "pkg")]
    )
    ctx = context_of(PROJECTS / "guide_shop", manifest)
    # Only dbt's own unique test says that the column is a key: not_null does
    # not, and a test of a package can mean something else.
    assert ctx.source_keys == (("shop", "orders", "id"),)


def test_a_project_with_no_source_test_has_no_source_key() -> None:
    ctx = context_of(PROJECTS / "guide_shop", MANIFESTS / "guide_shop.json")
    # The team tests the key of stg_shop__orders, a model, not of the source.
    assert ctx.source_keys == ()
