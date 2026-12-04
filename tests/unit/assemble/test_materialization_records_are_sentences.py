"""The records of how dbt builds each statement read as sentences.

Persona round 6, X7: "What your SQL does" showed two lowercase lines that
read like a log: `created model segment_totals (materialized='table')` and
`a dbt model is a SELECT. The CREATE statement around the SELECT becomes the
materialization config`. The page and the report of `dbtw convert` show the
action and the reason of these records as they are, so the engine text is
the place to fix: each is one or more full sentences, with a capital letter
at the start and a full stop at the end, and one word for the config:
"materialized config", never "materialization config".

The records are the ones that record the drafted materialization of a model
(`tier1.DRAFT_MATERIALIZATION_RECORDS`, `tier2.DRAFT_MATERIALIZATION_RECORDS`),
also after `assemble` adds that the file has no config or that a choice
replaced it.
"""

from __future__ import annotations

import pytest
from tests.unit.assemble.helpers import convert

from dbtw.core.assemble.assembler import _records_drafted_materialization
from dbtw.core.passes import Decision

# A CREATE TABLE in the end folder of guide_shop, whose default is 'table'.
_DEFAULT = (
    "CREATE TABLE segment_totals AS SELECT o.customer_id, SUM(o.amount) AS total "
    "FROM shop.orders o JOIN shop.customers c ON c.id = o.customer_id "
    "GROUP BY o.customer_id"
)
_SCRIPTS = {
    "create table, the folder default": _DEFAULT,
    "create view, not the default": _DEFAULT.replace("CREATE TABLE", "CREATE VIEW"),
    "truncate and insert": (
        "TRUNCATE TABLE daily;\n"
        "INSERT INTO daily SELECT o.customer_id, SUM(o.amount) AS total "
        "FROM shop.orders o JOIN shop.customers c ON c.id = o.customer_id "
        "GROUP BY o.customer_id;\n"
    ),
    "truncate and insert with a column list": (
        "TRUNCATE TABLE daily;\n"
        "INSERT INTO daily (customer_id, total) SELECT o.customer_id, SUM(o.amount) "
        "FROM shop.orders o JOIN shop.customers c ON c.id = o.customer_id "
        "GROUP BY o.customer_id;\n"
    ),
    "one select": (
        "SELECT o.customer_id, SUM(o.amount) AS total FROM shop.orders o "
        "JOIN shop.customers c ON c.id = o.customer_id GROUP BY o.customer_id"
    ),
}


def _records(sql: str) -> list[Decision]:
    change = convert(sql, project="guide_shop")
    records = [d for d in change.decisions if _records_drafted_materialization(d)]
    assert records, [d.key for d in change.decisions]
    return records


def _is_sentences(text: str) -> bool:
    return text[:1].isupper() and text.endswith(".") and ".." not in text


@pytest.mark.parametrize("sql", _SCRIPTS.values(), ids=_SCRIPTS.keys())
def test_each_record_of_a_drafted_materialization_is_full_sentences(sql: str) -> None:
    for record in _records(sql):
        assert _is_sentences(record.action), record.action
        assert _is_sentences(record.reason), record.reason
        for text in (record.action, record.reason):
            assert "materialization config" not in text, text


def test_the_record_of_a_folder_default_says_its_two_facts_as_sentences() -> None:
    (record,) = _records(_DEFAULT)
    assert record.action == (
        "The tool makes the model segment_totals with materialized='table'. "
        "The file of segment_totals has no materialized config."
    )
    assert record.reason == (
        "A dbt model is a SELECT. The CREATE statement around the SELECT becomes the "
        "materialized config of the model. The folder models/marts/marketing/ has the "
        "default 'table', so the file of segment_totals does not say it again."
    )


def test_a_record_that_a_choice_replaced_stays_full_sentences() -> None:
    """The reader builds the CREATE TABLE as a view: the record says that the
    choice replaced the drafted materialization, in sentences."""
    after = convert(_DEFAULT, project="guide_shop", materializations={"segment_totals": "view"})
    (record,) = [d for d in after.decisions if _records_drafted_materialization(d)]
    assert "replaced materialized='table' with materialized='view'" in record.action
    assert _is_sentences(record.action), record.action
    assert _is_sentences(record.reason), record.reason
