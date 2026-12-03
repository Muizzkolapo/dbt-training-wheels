"""The key of each model: the proposal (spec 14.3), the card that asks the
person to confirm it, and the key tests that the answer asks for (6.8.4).
"""

from __future__ import annotations

import dataclasses

import pytest
import sqlglot
from sqlglot import exp
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble import SingularKeyTest, UnknownAnswerError
from dbtw.core.assemble.keys import propose_key
from dbtw.core.passes.types import Answer, SchemaTest, answer_for


def _select(sql: str, dialect: str | None = None) -> exp.Select:
    node = sqlglot.parse_one(sql, read=dialect)
    assert isinstance(node, exp.Select)
    return node


# 1. The proposal ------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "select customer_id, order_date, sum(amount) as total from t "
            "group by customer_id, order_date",
            ("customer_id", "order_date"),
        ),
        # GROUP BY order, not SELECT order.
        (
            "select order_date, customer_id, count(*) as n from t group by customer_id, order_date",
            ("customer_id", "order_date"),
        ),
        ("select customer_id, sum(x) as s from t group by 1", ("customer_id",)),
        (
            "select date_trunc('day', ts) as day, count(*) as n from t "
            "group by date_trunc('day', ts)",
            ("day",),
        ),
        ("select o.customer_id, count(*) as n from o group by o.customer_id", ("customer_id",)),
        ("select o.customer_id, count(*) as n from o group by customer_id", ("customer_id",)),
    ],
)
def test_the_group_by_columns_are_the_proposal(sql, expected):
    assert propose_key(_select(sql), None) == expected


@pytest.mark.parametrize(
    "sql",
    [
        # A GROUP BY item that the SELECT does not return: the grain is a
        # column nobody can test, so there is no proposal -- and no fall
        # through to the `_id` rule either, which is not the grain here.
        "select order_id, sum(x) as s from t group by region, order_id",
        "select sum(x) as s from t group by region",
        "select region, sum(x) as s from t group by rollup(region)",
        "select region, sum(x) as s from t group by cube(region)",
        "select count(*) as n from t group by 2",
    ],
)
def test_a_group_by_that_is_not_all_returned_proposes_nothing(sql):
    assert propose_key(_select(sql), None) == ()


def test_group_by_all_proposes_every_column_that_is_not_an_aggregate():
    sql = "select region, order_date, sum(x) as s from t group by all"
    assert propose_key(_select(sql, "duckdb"), "duckdb") == ("region", "order_date")


def test_the_distinct_columns_are_the_proposal():
    assert propose_key(_select("select distinct customer_id, region from t"), None) == (
        "customer_id",
        "region",
    )


def test_distinct_on_proposes_its_on_columns():
    sql = "select distinct on (customer_id) customer_id, ts from t order by customer_id, ts"
    assert propose_key(_select(sql, "postgres"), "postgres") == ("customer_id",)


@pytest.mark.parametrize(
    "sql",
    [
        "select distinct * from t",
        "select distinct customer_id, amount * 2 from t",
    ],
)
def test_a_distinct_whose_columns_are_not_all_named_proposes_nothing(sql):
    assert propose_key(_select(sql), None) == ()


def test_group_by_wins_over_distinct_and_id():
    sql = "select distinct order_id, region, count(*) as n from t group by region, order_id"
    assert propose_key(_select(sql), None) == ("region", "order_id")


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select order_id, amount from t", ("order_id",)),
        ("select ORDER_ID, amount from t", ("ORDER_ID",)),
        ("select o.id as order_id, o.amount from o", ("order_id",)),
        # An aggregate is not a key column, so the one plain `_id` column is.
        ("select order_id, max(customer_id) as customer_id from t", ("order_id",)),
    ],
)
def test_the_one_unaggregated_id_column_is_the_proposal(sql, expected):
    assert propose_key(_select(sql), None) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "select order_id, customer_id, amount from t",
        "select amount, region from t",
        "select max(order_id) as order_id from t",
        # A star can hide a second `_id` column, so one named `_id` column is
        # not the only one.
        "select order_id, * from t",
        "select ordered_at, paid from t",
    ],
)
def test_no_id_column_or_several_proposes_nothing(sql):
    assert propose_key(_select(sql), None) == ()


# 2. The card ----------------------------------------------------------------

GROUPED = (
    "CREATE TABLE daily_totals AS SELECT customer_id, order_date, SUM(amount) AS total "
    "FROM raw.orders GROUP BY customer_id, order_date;\n"
)
ONE_ID = "CREATE TABLE order_amounts AS SELECT order_id, amount FROM raw.orders;\n"
NO_KEY = "CREATE TABLE amounts AS SELECT amount, region FROM raw.orders;\n"
MERGE_SQL = (
    "MERGE INTO dim_c AS t USING stg_c AS s ON t.id = s.id "
    "WHEN MATCHED THEN UPDATE SET t.* = s.* WHEN NOT MATCHED THEN INSERT *;\n"
)
TWO_KEY_APPEND = "INSERT INTO order_lines SELECT order_id, line_no, amount FROM stg_lines;\n"
ONE_ID_APPEND = "INSERT INTO revenue_events SELECT order_id, amount FROM stg_orders;\n"


def _card(change, model):
    (card,) = [d for d in change.decisions if d.key == f"assemble.key.{model}"]
    return card


def _incremental_question(change, table):
    (dec,) = [
        d
        for d in change.decisions
        if d.question and table in d.action and not d.key.startswith("assemble.")
    ]
    return dec


def _with_dbt_utils():
    ctx = context_for()
    return dataclasses.replace(ctx, packages=(*ctx.packages, "dbt_utils"))


def test_the_card_asks_to_confirm_the_proposed_key():
    card = _card(convert(GROUPED), "daily_totals")
    assert card.tier == 2
    assert card.question == "Is customer_id, order_date the key?"
    assert card.plain_reason.startswith("One row for each customer_id, order_date.")
    assert [o.kind for o in card.options] == ["key_yes", "key_change", "key_unknown"]
    assert [o.label for o in card.options] == ["Yes", "Change it", "I do not know"]
    assert card.chosen == "I do not know"
    assert card.subject is not None
    assert card.subject.table == "daily_totals"
    assert card.subject.columns == ("customer_id", "order_date")
    assert card.subject.candidates == ("customer_id", "order_date", "total")
    (change_it,) = [o for o in card.options if o.kind == "key_change"]
    assert change_it.columns_prompt


def test_an_unanswered_card_writes_no_key_test_and_records_the_key_as_unknown():
    change = convert(GROUPED)
    assert change.tests == ()
    assert change.singular_tests == ()
    assert change.key_unknown == ("stg_daily_totals",)


def test_i_do_not_know_writes_no_key_test_and_records_the_key_as_unknown():
    key = _card(convert(ONE_ID), "order_amounts").key
    change = convert(ONE_ID, answers={key: Answer("I do not know")})
    assert change.tests == ()
    assert change.singular_tests == ()
    assert change.key_unknown == ("stg_order_amounts",)
    assert _card(change, "order_amounts").chosen == "I do not know"


def test_yes_on_one_column_declares_unique_and_not_null():
    key = _card(convert(ONE_ID), "order_amounts").key
    change = convert(ONE_ID, answers={key: Answer("Yes")})
    assert change.tests == (
        SchemaTest("stg_order_amounts", "order_id", "unique"),
        SchemaTest("stg_order_amounts", "order_id", "not_null"),
    )
    assert change.singular_tests == ()
    assert change.key_unknown == ()
    card = _card(change, "order_amounts")
    assert card.chosen == "Yes"
    assert card.plain_reason.startswith("One row for each order_id.")


def test_yes_on_two_columns_without_dbt_utils_writes_a_singular_test():
    key = _card(convert(GROUPED), "daily_totals").key
    change = convert(GROUPED, answers={key: Answer("Yes")})
    assert change.tests == ()
    assert change.singular_tests == (
        SingularKeyTest("stg_daily_totals", ("customer_id", "order_date")),
    )
    assert change.singular_tests[0].path == "tests/stg_daily_totals_key_is_unique.sql"
    assert change.key_unknown == ()


def test_yes_on_two_columns_with_dbt_utils_declares_unique_combination_of_columns():
    ctx = _with_dbt_utils()
    key = _card(convert(GROUPED, context=ctx), "daily_totals").key
    change = convert(GROUPED, context=ctx, answers={key: Answer("Yes")})
    assert change.tests == (
        SchemaTest(
            "stg_daily_totals",
            "",
            "unique_combination_of_columns",
            ("customer_id", "order_date"),
        ),
    )
    assert change.singular_tests == ()


def test_the_yes_option_says_which_test_it_writes():
    without = _card(convert(GROUPED), "daily_totals")
    with_utils = _card(convert(GROUPED, context=_with_dbt_utils()), "daily_totals")
    (yes_without,) = [o for o in without.options if o.kind == "key_yes"]
    (yes_with,) = [o for o in with_utils.options if o.kind == "key_yes"]
    assert "tests/stg_daily_totals_key_is_unique.sql" in yes_without.effect
    assert "unique_combination_of_columns" in yes_with.effect
    assert "unique_combination_of_columns" not in yes_without.effect


def test_change_it_puts_the_tests_on_the_named_column():
    card = _card(convert(GROUPED), "daily_totals")
    answer = answer_for(card, "key_change", ("customer_id",))
    change = convert(GROUPED, answers={card.key: answer})
    assert change.tests == (
        SchemaTest("stg_daily_totals", "customer_id", "unique"),
        SchemaTest("stg_daily_totals", "customer_id", "not_null"),
    )
    card = _card(change, "daily_totals")
    assert card.chosen == "Change it"
    assert card.plain_reason.startswith("One row for each customer_id.")


def test_change_it_with_a_column_the_model_does_not_select_is_refused():
    key = _card(convert(GROUPED), "daily_totals").key
    with pytest.raises(UnknownAnswerError, match="does not select region"):
        convert(GROUPED, answers={key: Answer("Change it", ("customer_id", "region"))})


def test_change_it_with_no_columns_is_refused():
    key = _card(convert(GROUPED), "daily_totals").key
    with pytest.raises(UnknownAnswerError, match="with no columns"):
        convert(GROUPED, answers={key: Answer("Change it")})


def test_yes_with_columns_is_refused():
    key = _card(convert(GROUPED), "daily_totals").key
    with pytest.raises(UnknownAnswerError, match="takes no columns"):
        convert(GROUPED, answers={key: Answer("Yes", ("customer_id",))})


def test_with_no_proposal_the_card_asks_for_the_columns():
    card = _card(convert(NO_KEY), "amounts")
    assert card.question == "Which columns make one row of amounts unique?"
    assert [o.kind for o in card.options] == ["key_change", "key_unknown"]
    assert card.chosen == "I do not know"
    assert card.subject is not None
    assert card.subject.columns == ()
    with pytest.raises(UnknownAnswerError, match="does not offer 'Yes'"):
        convert(NO_KEY, answers={card.key: Answer("Yes")})
    change = convert(NO_KEY, answers={card.key: Answer("Change it", ("region",))})
    assert change.tests == (
        SchemaTest("stg_amounts", "region", "unique"),
        SchemaTest("stg_amounts", "region", "not_null"),
    )
    assert _card(change, "amounts").plain_reason.startswith("One row for each region.")


# 3. The key card and the incremental question --------------------------------


def test_a_merge_key_is_the_proposal_and_the_card_still_asks():
    """`id` does not end in `_id` and the body selects `*`, so only the ON
    clause of the MERGE can propose it."""
    card = _card(convert(MERGE_SQL), "dim_c")
    assert card.question == "Is id the key?"
    assert card.chosen == "I do not know"


def test_a_key_that_an_incremental_answer_names_is_the_proposal():
    question = _incremental_question(convert(TWO_KEY_APPEND), "order_lines")
    merge = answer_for(question, "merge", ("order_id", "line_no"))
    card = _card(convert(TWO_KEY_APPEND, answers={question.key: merge}), "order_lines")
    assert card.question == "Is order_id, line_no the key?"
    # Without that answer, the `_id` rule proposes the one `_id` column.
    assert _card(convert(TWO_KEY_APPEND), "order_lines").question == "Is order_id the key?"


def test_an_append_answer_to_a_merge_falls_back_to_the_select():
    question = _incremental_question(convert(MERGE_SQL), "dim_c")
    append = answer_for(question, "append")
    card = _card(convert(MERGE_SQL, answers={question.key: append}), "dim_c")
    # The body is `SELECT *`, so the SELECT proposes nothing.
    assert card.question == "Which columns make one row of dim_c unique?"


def test_a_checked_merge_and_a_yes_declare_the_unique_test_once():
    first = convert(ONE_ID_APPEND)
    question = _incremental_question(first, "revenue_events")
    checked = answer_for(question, "merge_checked", ("order_id",))
    card = _card(convert(ONE_ID_APPEND, answers={question.key: checked}), "revenue_events")
    change = convert(ONE_ID_APPEND, answers={question.key: checked, card.key: Answer("Yes")})
    assert sorted((t.column, t.test) for t in change.tests) == [
        ("order_id", "not_null"),
        ("order_id", "unique"),
    ]


def test_a_checked_merge_alone_keeps_its_one_unique_test_and_the_key_stays_unknown():
    question = _incremental_question(convert(ONE_ID_APPEND), "revenue_events")
    checked = answer_for(question, "merge_checked", ("order_id",))
    change = convert(ONE_ID_APPEND, answers={question.key: checked})
    assert [(t.column, t.test) for t in change.tests] == [("order_id", "unique")]
    assert change.key_unknown == tuple(m.name for m in change.models)
    assert len(change.key_unknown) == 1


def test_every_model_has_its_own_card():
    change = convert(GROUPED + ONE_ID)
    keys = sorted(d.key for d in change.decisions if d.key.startswith("assemble.key."))
    assert keys == ["assemble.key.daily_totals", "assemble.key.order_amounts"]


# 4. Lifted clean copies and seeds --------------------------------------------

CLEAN_COPY_SQL = (
    "CREATE TABLE paid AS WITH p AS (SELECT order_id, paid FROM raw.payments) "
    "SELECT o.id, p.paid FROM raw.orders AS o JOIN p ON p.order_id = o.id;\n"
)
SEED_SQL = (
    "INSERT INTO order_report WITH codes(code, name) AS (VALUES (1, 'Placed'), (2, 'Shipped')) "
    "SELECT o.id, c.name FROM orders AS o JOIN codes AS c ON c.code = o.code;\n"
)


def test_an_accepted_clean_copy_is_a_model_with_its_own_key_card():
    first = convert(CLEAN_COPY_SQL, project="guide_shop")
    (copy_card,) = [d for d in first.decisions if d.key == "assemble.clean_copy.paid.raw.payments"]
    accepted = {copy_card.key: answer_for(copy_card, "accept")}
    change = convert(CLEAN_COPY_SQL, project="guide_shop", answers=accepted)
    cards = {d.key: d for d in change.decisions if d.key.startswith("assemble.key.")}
    assert sorted(cards) == ["assemble.key.paid", "assemble.key.stg_payments"]
    # The clean copy proposes its own key, read off its own SELECT.
    assert cards["assemble.key.stg_payments"].question == "Is order_id the key?"
    assert cards["assemble.key.stg_payments"].model == "stg_payments"
    # Declined, the step stays in the model, and only the model has a card.
    declined = [d.key for d in first.decisions if d.key.startswith("assemble.key.")]
    assert declined == ["assemble.key.paid"]


def test_a_seed_is_not_a_model_and_has_no_key_card():
    first = convert(SEED_SQL)
    (seed_card,) = [d for d in first.decisions if d.key.startswith("assemble.seed.")]
    change = convert(SEED_SQL, answers={seed_card.key: answer_for(seed_card, "accept")})
    assert change.seeds
    keys = [d.key for d in change.decisions if d.key.startswith("assemble.key.")]
    assert keys == ["assemble.key.order_report"]
