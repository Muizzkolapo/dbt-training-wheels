"""The naming prefix rule that the old walk and the guide share."""

from __future__ import annotations

import pytest

from dbtw.core.prefix import name_prefix, shared_prefix


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("stg_shop__orders", "stg_"),
        ("fct_orders", "fct_"),
        ("orders", None),
        ("Stg_orders", None),
        ("_orders", None),
        ("2024_orders", None),
    ],
)
def test_name_prefix(name: str, expected: str | None) -> None:
    assert name_prefix(name) == expected


def test_shared_prefix_of_names_that_all_have_it() -> None:
    assert shared_prefix(["stg_a", "stg_b", "stg_c"]) == "stg_"


@pytest.mark.parametrize(
    "names",
    [
        [],
        ["stg_a"],
        ["stg_a", "fct_b"],
        ["stg_a", "b"],
        ["a", "b"],
    ],
)
def test_shared_prefix_is_none(names: list[str]) -> None:
    assert shared_prefix(names) is None
