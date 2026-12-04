"""The key test file of a key of several columns (spec 6.8.4, 14.3; persona round 6, X3).

The term "primary key" says "no repeated values and no empty values". The
built-in tests check both for a key of one column (`unique` and `not_null`).
The file for a key of several columns must check both too: it returns a row
for a repeated key value, and a row for a key column with no value.
"""

from __future__ import annotations

import duckdb

from dbtw.core.assemble import SingularKeyTest
from dbtw.core.emit.render import render_key_test

TEST = SingularKeyTest("lines", ("order_id", "line_no"), "tests")


def _failing_rows(rows: list[tuple[int | None, int | None]]) -> list[tuple]:
    """The rows that the key test returns over a table `lines` with `rows`."""
    con = duckdb.connect()
    con.execute("create table lines (order_id integer, line_no integer)")
    if rows:
        con.executemany("insert into lines values (?, ?)", rows)
    sql = render_key_test(TEST).replace("{{ ref('lines') }}", "lines")
    return con.execute(sql).fetchall()


def test_a_table_with_one_row_for_each_key_passes():
    assert _failing_rows([(1, 1), (1, 2), (2, 1)]) == []


def test_a_repeated_key_value_fails():
    assert _failing_rows([(1, 1), (1, 1), (2, 1)]) == [(1, 1, 2)]


def test_an_empty_value_in_any_key_column_fails():
    assert _failing_rows([(1, 1), (None, 2)]) == [(None, 2, 1)]
    assert _failing_rows([(1, 1), (3, None)]) == [(3, None, 1)]


def test_the_file_says_that_it_checks_empty_values():
    text = render_key_test(TEST)
    assert text.splitlines()[1] == (
        "-- The test fails when it returns a row: a key value on more than one row, "
        "or a row with no value in a key column."
    )
