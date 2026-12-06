"""The naming prefix rule that the engine and the guide share."""

from __future__ import annotations

import pytest

from dbtw.core.prefix import name_prefix, several_prefixes, shared_prefix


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


def test_a_word_of_one_name_is_no_prefix():
    """issue #78: datawaves offered blue_ (blue_chip_index) and golden_ as prefixes."""
    names = ["blue_chip_index", "golden_index", "idx_a", "idx_b"]
    assert several_prefixes(names) == ("idx_",)


def test_a_known_prefix_counts_on_one_name():
    assert several_prefixes(["fct_orders", "customers", "orders"]) == ("fct_",)


def test_only_words_of_one_name_give_no_prefix():
    assert several_prefixes(["blue_chip_index", "golden_index", "smart_money"]) == ()
