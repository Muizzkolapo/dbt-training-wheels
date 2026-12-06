"""The file read check: a CAUTION for each file that a model reads itself. Pure.

Group 1 newbie walk (tw_campaign_finance, issue #102): the pasted SQL read
`read_csv_auto('data/x.csv')`, and the tool wrote the call into the model
with no word. dbt runs a model in the warehouse, and a model reads its data
with source() or ref(). The team of that project declares a source on those
files. The check records one CAUTION for each read of a file: a DuckDB
function that reads a file (`read_csv_auto`, `read_parquet`, ...), or a file
path as a table name (`FROM 'data/x.csv'`). It refuses nothing: only the
person knows if the file is right. When a seed of the team has the name of
the file, the CAUTION names the seed.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import PurePosixPath

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.reuse import CAUTION
from dbtw.core.passes.types import Decision

FILE_KIND = "file_read"
FILE_PREFIX = f"assemble.{FILE_KIND}."

# The DuckDB functions that read a file. sqlglot reads some of them as a
# function class of its own, and the others as an anonymous function.
_READERS = frozenset(
    {
        "read_csv",
        "read_csv_auto",
        "csv_scan",
        "read_parquet",
        "parquet_scan",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_ndjson_auto",
    }
)
_FILE_ENDINGS = (".csv", ".parquet", ".json", ".ndjson", ".tsv", ".txt", ".gz")


def file_reads(body: str, dialect: str | None) -> tuple[tuple[str, str], ...]:
    """(path, how) of each file that `body` reads, in the order of the SQL.

    `how` is the name of the function, or "" for a path as a table name. A
    body that does not parse reads no file.
    """
    try:
        root = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return ()
    found: list[tuple[str, str]] = []
    for table in root.find_all(exp.Table):
        this = table.this
        if isinstance(this, exp.Func):
            name = (this.name if isinstance(this, exp.Anonymous) else this.sql_name()).casefold()
            if name not in _READERS:
                continue
            first = this.expressions[0] if this.expressions else this.this
            path = first.name if isinstance(first, exp.Literal) and first.is_string else ""
            found.append((path, name))
        elif (
            isinstance(this, exp.Identifier)
            and this.quoted
            and this.name.casefold().endswith(_FILE_ENDINGS)
        ):
            found.append((this.name, ""))
    return tuple(found)


def file_records(
    draft: str, body: str, dialect: str | None, seeds: Collection[str]
) -> list[Decision]:
    """One tier-2 CAUTION record for each file that the draft `draft` reads.

    `seeds` are the names of the seeds of the team. Each record names the
    draft in `model`, as the join check does.
    """
    by_name = {seed.casefold(): seed for seed in seeds}
    records: list[Decision] = []
    for index, (path, how) in enumerate(file_reads(body, dialect)):
        shown = f"the file {path}" if path else "a file"
        call = f", with {how}()" if how else ""
        note = (
            f"{draft} reads {shown} itself{call}. A dbt model reads its data with "
            "source() or ref(). If your team declares a source on this file, read that source."
        )
        stem = PurePosixPath(path).name.split(".")[0].casefold() if path else ""
        seed = by_name.get(stem)
        if seed is not None:
            note += f" Your team has the seed {seed}: read it with ref('{seed}')."
        records.append(
            Decision(
                key=f"{FILE_PREFIX}{draft}.{index}",
                tier=2,
                action=f"file read check of {draft}: {note}",
                reason=f"{CAUTION} {note}",
                plain_reason=f"{CAUTION} {note}",
                source_file="",
                line_start=0,
                line_end=0,
                model=draft,
            )
        )
    return records
