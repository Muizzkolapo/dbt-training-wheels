"""The key test lines of the pull request summary say only what the tests check.

A primary key has no repeated values and no empty values (persona round 6,
X3). A line says "no row has an empty key column" only when a `not_null`
test checks each key column, or for a key test file, which checks both.
"""

from __future__ import annotations

import dataclasses

from tests.unit.assemble.helpers import convert

from dbtw.core import copy
from dbtw.core.assemble import SingularKeyTest
from dbtw.core.passes import SchemaTest
from dbtw.web.guide_add import _key_test_lines

BASE = convert("SELECT customer_id, count(*) AS n FROM shop.orders GROUP BY customer_id")


def _lines(tests, singular=()):
    return _key_test_lines(dataclasses.replace(BASE, tests=tests, singular_tests=singular))


def test_unique_and_not_null_on_one_column_say_both_checks():
    tests = (SchemaTest("m", "id", "unique"), SchemaTest("m", "id", "not_null"))
    assert _lines(tests) == [copy.text("add.summary.key_test", model="m", columns="id")]


def test_unique_alone_says_only_the_repeated_values():
    # The checked merge of an incremental model declares `unique` alone.
    assert _lines((SchemaTest("m", "id", "unique"),)) == [
        copy.text("add.summary.key_test.repeats", model="m", columns="id")
    ]


def test_a_combination_says_both_checks_only_with_not_null_on_each_column():
    combo = SchemaTest("m", "", "unique_combination_of_columns", ("a", "b"))
    full = (combo, SchemaTest("m", "a", "not_null"), SchemaTest("m", "b", "not_null"))
    assert _lines(full) == [copy.text("add.summary.key_test", model="m", columns="a and b")]
    part = (combo, SchemaTest("m", "a", "not_null"))
    assert _lines(part) == [copy.text("add.summary.key_test.repeats", model="m", columns="a and b")]


def test_a_key_test_file_says_both_checks():
    test = SingularKeyTest("m", ("a", "b"), "tests")
    line = copy.text("add.summary.key_test.file", path=test.path, model="m", columns="a and b")
    assert _lines((), (test,)) == [line]
    assert line.endswith("and no row has an empty key column.")
