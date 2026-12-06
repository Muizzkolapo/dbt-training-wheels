"""The join check of the engine (persona rounds after S4: finding 8, R3, T1, U2, V1).

Five of five personas in six rounds saw a wrong join reach a green build with
no warning. The check reads each SELECT of the pasted SQL and records a
CAUTION for each join that it can read and that looks wrong. It refuses
nothing: the SQL can be right.

1. Key name mismatch: a JOIN ON equality between two key columns (`<x>_id`
   or `id`) that name different things.
2. Fan-out: `SUM`, `AVG` or `COUNT` of a column of table A, when A joins B on
   columns that are not known to be unique in B.
3. No note when the check cannot resolve a column or a table.
"""

from __future__ import annotations

import dataclasses

from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core import copy
from dbtw.core.assemble.joins import join_notes
from dbtw.core.passes import answer_for


def _notes(sql: str, *, context=None) -> list[str]:
    change = convert(sql, project="guide_shop", context=context)
    (model,) = [m for m in change.models if m.source_indices]
    return list(join_notes(change, model.name))


def _mismatch(a: str, b: str, a_column: str, b_column: str) -> str:
    return copy.text("engine.join.key_mismatch", a=a, b=b, a_column=a_column, b_column=b_column)


def _fan_out(aggregate: str, a: str, b: str) -> str:
    return copy.text("engine.join.fan_out", aggregate=aggregate, a=a, b=b)


# 1. The e2e script: the wrong join of the persona rounds ----------------------


def test_the_script_of_the_persona_rounds_gets_the_key_note_and_the_fan_out_notes():
    notes = _notes(SCRIPT)
    assert notes == [
        _mismatch("o", "i", "o.customer_id", "i.order_id"),
        _fan_out("SUM(o.amount)", "o", "i"),
        _fan_out("COUNT(i.sku)", "i", "o"),
    ]


def test_the_notes_are_caution_records_and_not_refusals():
    change = convert(SCRIPT, project="guide_shop")
    records = [d for d in change.decisions if d.key.startswith("assemble.join_check.")]
    assert [d.tier for d in records] == [2, 2, 2]
    assert all(d.reason.startswith("CAUTION: ") and not d.question for d in records)
    assert {d.model for d in records} == {"segment_totals"}
    # The model is still made.
    assert [m.name for m in change.models] == ["segment_totals"]


def test_the_notes_stay_after_the_reuse_and_the_seed_answers():
    first = convert(SCRIPT, project="guide_shop")
    answers = {}
    for decision in first.decisions:
        if decision.question and decision.key.startswith(("assemble.reuse.", "assemble.seed.")):
            (accept,) = [o for o in decision.options if o.answer_id != "decline"]
            answers[decision.key] = answer_for(decision, accept.answer_id)
    change = convert(SCRIPT, project="guide_shop", answers=answers)
    # The reuse rewrote the step `o`, and the seed replaced the list. The notes
    # read the pasted SQL.
    assert len(answers) == 2
    assert [s.name for s in change.seeds] == ["segment_totals_segments"]
    (model,) = change.models
    assert "stg_shop__orders" in model.body and "VALUES" not in model.body.upper()
    assert list(join_notes(change, "segment_totals")) == _notes(SCRIPT)


# 2. Key name mismatch ------------------------------------------------------------


def test_id_against_the_key_of_the_table_name_is_no_note():
    sql = (
        "SELECT o.id, c.name FROM shop.orders AS o JOIN shop.customers AS c ON c.id = o.customer_id"
    )
    assert _notes(sql) == []


def test_id_against_the_key_of_a_cte_that_reads_the_table_is_no_note():
    sql = (
        "WITH c AS (SELECT id, name FROM shop.customers) "
        "SELECT o.id, c.name FROM shop.orders AS o JOIN c ON c.id = o.customer_id"
    )
    assert _notes(sql) == []


def test_id_against_the_key_of_another_table_is_a_note():
    sql = "SELECT o.id, u.name FROM shop.orders AS o JOIN shop.users AS u ON u.id = o.customer_id"
    assert _notes(sql) == [_mismatch("o", "u", "o.customer_id", "u.id")]


def test_two_keys_with_the_same_name_are_no_note():
    sql = (
        "SELECT o.id, c.name FROM shop.orders AS o "
        "JOIN shop.customers AS c ON c.customer_id = o.customer_id"
    )
    assert _notes(sql) == []


def test_a_key_against_a_column_that_is_not_a_key_is_no_note():
    sql = (
        "SELECT o.id, c.name FROM shop.orders AS o "
        "JOIN shop.customers AS c ON c.email = o.customer_id"
    )
    assert _notes(sql) == []


def test_a_self_join_on_id_is_no_note():
    sql = (
        "SELECT e.name, m.name AS manager FROM shop.staff AS e "
        "JOIN shop.staff AS m ON m.id = e.manager_id"
    )
    assert _notes(sql) == []


def test_columns_with_no_table_in_a_join_of_raw_tables_are_no_note():
    # The tool cannot tell which table has order_id and which has customer_id.
    sql = "SELECT a.x FROM shop.a AS a JOIN shop.b AS b ON order_id = customer_id"
    assert _notes(sql) == []


def test_a_column_with_no_table_beside_a_column_with_a_table_is_no_note():
    # order_id has no table, and the tool does not know the columns of shop.a.
    sql = "SELECT a.x FROM shop.a AS a JOIN shop.b AS b ON b.customer_id = order_id"
    assert _notes(sql) == []


def test_a_column_with_no_table_resolves_through_the_columns_of_ctes():
    sql = (
        "WITH a AS (SELECT customer_id, amount FROM shop.orders), "
        "b AS (SELECT order_id, sku FROM shop.order_items) "
        "SELECT customer_id FROM a JOIN b ON order_id = customer_id"
    )
    assert _notes(sql) == [_mismatch("a", "b", "a.customer_id", "b.order_id")]


def test_a_mismatch_inside_a_cte_is_a_note():
    sql = (
        "WITH j AS (SELECT o.id FROM shop.orders AS o "
        "JOIN shop.order_items AS i ON i.order_id = o.customer_id) SELECT id FROM j"
    )
    assert _notes(sql) == [_mismatch("o", "i", "o.customer_id", "i.order_id")]


# 3. Fan-out under an aggregate ---------------------------------------------------


def test_a_join_on_the_tested_key_of_a_team_model_is_no_note():
    sql = (
        "SELECT c.customer_name, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN stg_shop__customers AS c ON c.customer_id = o.customer_id "
        "GROUP BY c.customer_name"
    )
    assert _notes(sql) == []


def test_a_join_on_an_untested_column_of_a_team_model_is_a_note():
    sql = (
        "SELECT c.customer_name, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN stg_shop__customers AS c ON c.customer_name = o.customer_name "
        "GROUP BY c.customer_name"
    )
    assert _notes(sql) == [_fan_out("SUM(o.amount)", "o", "c")]


def _untested(model: str):
    """guide_shop with no unique test on the team model `model`."""
    ctx = context_for("guide_shop")
    return dataclasses.replace(ctx, model_keys=tuple(k for k in ctx.model_keys if k[0] != model))


CUSTOMERS = (
    "SELECT c.name, SUM(o.amount) AS total FROM shop.orders AS o "
    "JOIN shop.customers AS c ON c.id = o.customer_id GROUP BY c.name"
)


def test_a_join_on_the_tested_key_of_a_source_is_no_note():
    ctx = dataclasses.replace(
        _untested("stg_shop__customers"), source_keys=(("shop", "customers", "id"),)
    )
    assert _notes(CUSTOMERS, context=ctx) == []


def test_a_raw_column_that_a_team_clean_up_model_tests_as_its_key_is_unique():
    # stg_shop__customers returns `id as customer_id`, and the team tests customer_id.
    assert _notes(CUSTOMERS) == []
    # With no team test on that model, the tool knows nothing of shop.customers.id.
    assert _notes(CUSTOMERS, context=_untested("stg_shop__customers")) == [
        _fan_out("SUM(o.amount)", "o", "c")
    ]


def test_a_cte_that_groups_by_the_join_column_is_no_note():
    sql = (
        "WITH t AS (SELECT order_id, COUNT(*) AS n FROM shop.order_items GROUP BY order_id) "
        "SELECT o.id, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN t ON t.order_id = o.id GROUP BY o.id"
    )
    assert _notes(sql) == []


def test_a_cte_that_groups_by_more_columns_than_the_join_is_a_note():
    sql = (
        "WITH t AS (SELECT order_id, sku, COUNT(*) AS n FROM shop.order_items "
        "GROUP BY order_id, sku) "
        "SELECT o.id, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN t ON t.order_id = o.id GROUP BY o.id"
    )
    assert _notes(sql) == [_fan_out("SUM(o.amount)", "o", "t")]


def test_a_join_on_every_column_of_a_grouped_cte_is_no_note():
    sql = (
        "WITH t AS (SELECT order_id, sku, COUNT(*) AS n FROM shop.order_items "
        "GROUP BY order_id, sku) "
        "SELECT o.id, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN t ON t.order_id = o.id AND t.sku = o.sku GROUP BY o.id"
    )
    assert _notes(sql) == []


def test_a_values_list_with_one_row_for_each_join_value_is_no_note():
    sql = (
        "WITH s (customer_id, segment) AS (VALUES (1, 'vip'), (2, 'new')) "
        "SELECT s.segment, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN s ON s.customer_id = o.customer_id GROUP BY s.segment"
    )
    assert _notes(sql) == []


def test_a_values_list_with_a_repeated_join_value_is_a_note():
    sql = (
        "WITH s (customer_id, segment) AS (VALUES (1, 'vip'), (1, 'new')) "
        "SELECT s.segment, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN s ON s.customer_id = o.customer_id GROUP BY s.segment"
    )
    assert _notes(sql) == [_fan_out("SUM(o.amount)", "o", "s")]


def test_avg_is_checked_and_count_distinct_and_count_star_are_not():
    base = (
        "SELECT o.id, {agg} AS x FROM shop.orders AS o "
        "JOIN shop.order_items AS i ON i.order_id = o.id GROUP BY o.id"
    )
    assert _notes(base.format(agg="AVG(o.amount)")) == [_fan_out("AVG(o.amount)", "o", "i")]
    assert _notes(base.format(agg="COUNT(DISTINCT o.amount)")) == []
    assert _notes(base.format(agg="COUNT(*)")) == []


def test_a_join_with_no_aggregate_is_no_fan_out_note():
    sql = "SELECT o.id, i.sku FROM shop.orders AS o JOIN shop.order_items AS i ON i.order_id = o.id"
    assert _notes(sql) == []


def test_a_table_that_the_tool_cannot_resolve_is_no_note():
    # `mystery` has no schema, is no team model and no table of the script.
    sql = (
        "SELECT o.id, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN mystery AS m ON m.order_id = o.id GROUP BY o.id"
    )
    assert _notes(sql) == []


def test_an_aggregate_of_columns_of_two_tables_is_no_note():
    sql = (
        "SELECT o.id, SUM(o.amount * i.qty) AS total FROM shop.orders AS o "
        "JOIN shop.order_items AS i ON i.order_id = o.id GROUP BY o.id"
    )
    assert _notes(sql) == []


def test_conditions_in_brackets_are_read():
    sql = (
        "WITH t AS (SELECT order_id, sku, COUNT(*) AS n FROM shop.order_items "
        "GROUP BY order_id, sku) "
        "SELECT o.id, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN t ON (t.order_id = o.id AND (t.sku = o.sku)) "
        "JOIN shop.users AS u ON (u.id = o.customer_id) GROUP BY o.id"
    )
    assert _notes(sql) == [
        _mismatch("o", "u", "o.customer_id", "u.id"),
        _fan_out("SUM(o.amount)", "o", "u"),
    ]


def test_a_join_condition_with_or_is_no_note():
    sql = (
        "SELECT o.id, SUM(o.amount) AS total FROM shop.orders AS o "
        "JOIN shop.order_items AS i ON i.order_id = o.id OR i.order_id = o.parent_id "
        "GROUP BY o.id"
    )
    assert _notes(sql) == []


def test_a_count_grouped_by_the_join_column_of_the_other_table_is_no_fan_out_note():
    """tw_campaign_finance (issue #102): COUNT after a LEFT JOIN, grouped by the
    join column of the kept side, is one count for each row of that side."""
    grouped = (
        "CREATE TABLE refund_counts AS SELECT r.id, COUNT(p.amount) AS paid "
        "FROM shop.refunds r LEFT JOIN shop.payments p ON p.refund_id = r.id "
        "GROUP BY r.id"
    )
    assert _notes(grouped) == []
    # Grouped by another column, the note stays.
    other = grouped.replace("SELECT r.id,", "SELECT r.kind,").replace(
        "GROUP BY r.id", "GROUP BY r.kind"
    )
    assert _notes(other) == [_fan_out("COUNT(p.amount)", "p", "r")]
