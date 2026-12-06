"""The file read check (issue #102): a CAUTION for each file that a model reads itself."""

from __future__ import annotations

import dataclasses

import pytest
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble.files import FILE_PREFIX, file_reads

READ = (
    "CREATE TABLE donors AS SELECT name, SUM(amount) AS total "
    "FROM read_csv_auto('data/contributions.csv') GROUP BY name"
)


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ("SELECT * FROM read_csv_auto('data/x.csv')", (("data/x.csv", "read_csv_auto"),)),
        ("SELECT * FROM read_parquet('a/*.parquet')", (("a/*.parquet", "read_parquet"),)),
        ("SELECT * FROM 'data/x.csv'", (("data/x.csv", ""),)),
        ("SELECT * FROM shop.orders", ()),
        ("SELECT * FROM generate_series(1, 3)", ()),
    ],
)
def test_file_reads_finds_each_file_that_the_sql_reads(body: str, found: tuple) -> None:
    assert file_reads(body, "duckdb") == found


def test_a_model_that_reads_a_file_gets_a_caution_and_is_still_made() -> None:
    change = convert(READ, project="guide_shop", dialect="duckdb")
    assert [m.name for m in change.models] == ["donors"]
    (record,) = [d for d in change.decisions if d.key.startswith(FILE_PREFIX)]
    assert record.tier == 2 and not record.question
    assert record.reason == (
        "CAUTION: donors reads the file data/contributions.csv itself, with read_csv_auto(). "
        "A dbt model reads its data with source() or ref(). If your team declares a source "
        "on this file, read that source."
    )


def test_the_caution_names_the_seed_of_the_team_with_the_name_of_the_file() -> None:
    ctx = context_for("guide_shop")
    ctx = dataclasses.replace(ctx, existing_seeds=(*ctx.existing_seeds, "contributions"))
    change = convert(READ, context=ctx, dialect="duckdb")
    (record,) = [d for d in change.decisions if d.key.startswith(FILE_PREFIX)]
    assert record.reason.endswith(
        "Your team has the seed contributions: read it with ref('contributions')."
    )
