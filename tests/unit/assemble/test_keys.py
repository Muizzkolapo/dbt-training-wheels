"""The key of each model: the proposal (spec 14.3), the card that asks the
person to confirm it, and the key tests that the answer asks for (6.8.4).
"""

from __future__ import annotations

import dataclasses

import pytest
import sqlglot
from sqlglot import exp
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble import SingularKeyTest, UnknownAnswerError, UnofferedAnswerError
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
    assert propose_key(_select(sql), None, {}) == expected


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
    assert propose_key(_select(sql), None, {}) == ()


def test_group_by_all_proposes_every_column_that_is_not_an_aggregate():
    sql = "select region, order_date, sum(x) as s from t group by all"
    assert propose_key(_select(sql, "duckdb"), "duckdb", {}) == ("region", "order_date")


def test_the_distinct_columns_are_the_proposal():
    assert propose_key(_select("select distinct customer_id, region from t"), None, {}) == (
        "customer_id",
        "region",
    )


def test_distinct_on_proposes_its_on_columns():
    sql = "select distinct on (customer_id) customer_id, ts from t order by customer_id, ts"
    assert propose_key(_select(sql, "postgres"), "postgres", {}) == ("customer_id",)


@pytest.mark.parametrize(
    "sql",
    [
        "select distinct * from t",
        "select distinct customer_id, amount * 2 from t",
    ],
)
def test_a_distinct_whose_columns_are_not_all_named_proposes_nothing(sql):
    assert propose_key(_select(sql), None, {}) == ()


def test_group_by_wins_over_distinct_and_id():
    sql = "select distinct order_id, region, count(*) as n from t group by region, order_id"
    assert propose_key(_select(sql), None, {}) == ("region", "order_id")


@pytest.mark.parametrize(
    "sql",
    [
        # Persona round after S4, finding 4: in a copy of order items, one
        # order_id is on many rows. A name says nothing about the grain.
        "select order_id, sku from shop.order_items",
        "select order_id, amount from t",
        "select o.id as order_id, o.amount from o",
        "select id, customer_id, amount from t",
        "select ID, region from t",
        "select order_id, customer_id, amount from t",
        "select amount, region from t",
        "select order_id, * from t",
    ],
)
def test_a_column_name_alone_proposes_nothing(sql):
    assert propose_key(_select(sql), None, {}) == ()


# The team's unique test on shop.order_items.item_id (`known_keys`).
ITEM_KEY = {("shop", "order_items"): ("item_id",)}


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select item_id, order_id, sku from shop.order_items", ("item_id",)),
        # A new name keeps the column, and a filter keeps it unique.
        ("select i.item_id as line_id, i.sku from shop.order_items as i", ("line_id",)),
        ("select order_id, item_id from shop.order_items where sku <> 'x'", ("item_id",)),
        # Case of the relation and of the column does not matter.
        ("select ITEM_ID, sku from SHOP.Order_Items", ("ITEM_ID",)),
    ],
)
def test_a_column_that_a_team_unique_test_checks_is_the_proposal(sql, expected):
    assert propose_key(_select(sql), None, ITEM_KEY) == expected


@pytest.mark.parametrize(
    "sql",
    [
        # The tested column is not returned.
        "select order_id, sku from shop.order_items",
        # A join can repeat each row of the tested table.
        "select i.item_id, o.amount from shop.order_items i join shop.orders o "
        "on o.id = i.order_id",
        # An expression of the column is not the column.
        "select item_id + 1 as next_id, sku from shop.order_items",
        # An aggregate collapses the rows.
        "select item_id, count(*) over () as n, max(sku) as sku from shop.order_items",
        # Another table with a column of the same name.
        "select item_id, sku from shop.returns",
        # No schema: the relation cannot be a declared raw table.
        "select item_id, sku from order_items",
    ],
)
def test_a_tested_column_proposes_nothing_where_it_is_not_the_grain(sql):
    assert propose_key(_select(sql), None, ITEM_KEY) == ()


def test_group_by_wins_over_a_tested_column():
    sql = "select order_id, count(item_id) as n from shop.order_items group by order_id"
    assert propose_key(_select(sql), None, ITEM_KEY) == ("order_id",)


# 2. The card ----------------------------------------------------------------

GROUPED = (
    "CREATE TABLE daily_totals AS SELECT customer_id, order_date, SUM(amount) AS total "
    "FROM raw.orders GROUP BY customer_id, order_date;\n"
)
ONE_ID = (
    "CREATE TABLE order_amounts AS SELECT order_id, SUM(amount) AS amount FROM raw.orders "
    "GROUP BY order_id;\n"
)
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
    assert [o.label for o in card.options] == [
        "Yes: customer_id, order_date",
        "Change it",
        "I do not know",
    ]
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
    assert change.key_unknown == ("daily_totals",)


def test_i_do_not_know_writes_no_key_test_and_records_the_key_as_unknown():
    key = _card(convert(ONE_ID), "order_amounts").key
    change = convert(ONE_ID, answers={key: Answer("I do not know")})
    assert change.tests == ()
    assert change.singular_tests == ()
    assert change.key_unknown == ("order_amounts",)
    assert _card(change, "order_amounts").chosen == "I do not know"


def test_yes_on_one_column_declares_unique_and_not_null():
    key = _card(convert(ONE_ID), "order_amounts").key
    change = convert(ONE_ID, answers={key: Answer("Yes: order_id")})
    assert change.tests == (
        SchemaTest("order_amounts", "order_id", "unique"),
        SchemaTest("order_amounts", "order_id", "not_null"),
    )
    assert change.singular_tests == ()
    assert change.key_unknown == ()
    card = _card(change, "order_amounts")
    assert card.chosen == "Yes: order_id"
    assert card.plain_reason.startswith("One row for each order_id.")


def test_yes_on_two_columns_without_dbt_utils_writes_a_singular_test():
    key = _card(convert(GROUPED), "daily_totals").key
    change = convert(GROUPED, answers={key: Answer("Yes: customer_id, order_date")})
    assert change.tests == ()
    assert change.singular_tests == (
        SingularKeyTest("daily_totals", ("customer_id", "order_date"), "tests"),
    )
    assert change.singular_tests[0].path == "tests/daily_totals_key_is_unique.sql"
    assert change.key_unknown == ()


def test_yes_on_two_columns_with_dbt_utils_declares_unique_combination_and_not_null():
    ctx = _with_dbt_utils()
    key = _card(convert(GROUPED, context=ctx), "daily_totals").key
    change = convert(GROUPED, context=ctx, answers={key: Answer("Yes: customer_id, order_date")})
    # A primary key has no repeated values and no empty values (persona round
    # 6, X3): the combination test checks the first, not_null the second.
    assert change.tests == (
        SchemaTest(
            "daily_totals",
            "",
            "unique_combination_of_columns",
            ("customer_id", "order_date"),
        ),
        SchemaTest("daily_totals", "customer_id", "not_null"),
        SchemaTest("daily_totals", "order_date", "not_null"),
    )
    assert change.singular_tests == ()
    card = _card(change, "daily_totals")
    assert "the test `not_null` on each of them" in card.reason
    assert card.plain_reason.endswith(
        "A check now fails if two rows have the same values in customer_id, order_date, "
        "or if a row has no value in one of them."
    )


def test_yes_on_two_columns_without_dbt_utils_says_that_the_file_checks_empty_values():
    key = _card(convert(GROUPED), "daily_totals").key
    change = convert(GROUPED, answers={key: Answer("Yes: customer_id, order_date")})
    card = _card(change, "daily_totals")
    assert "The test also fails when a row has no value in one of these columns." in card.reason
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert yes.effect.endswith("or when a row has no value in one of them.")


def test_the_yes_option_says_which_test_it_writes():
    without = _card(convert(GROUPED), "daily_totals")
    with_utils = _card(convert(GROUPED, context=_with_dbt_utils()), "daily_totals")
    (yes_without,) = [o for o in without.options if o.kind == "key_yes"]
    (yes_with,) = [o for o in with_utils.options if o.kind == "key_yes"]
    assert "tests/daily_totals_key_is_unique.sql" in yes_without.effect
    assert "unique_combination_of_columns" in yes_with.effect
    assert "unique_combination_of_columns" not in yes_without.effect


def test_change_it_puts_the_tests_on_the_named_column():
    card = _card(convert(GROUPED), "daily_totals")
    answer = answer_for(card, "key_change", ("customer_id",))
    change = convert(GROUPED, answers={card.key: answer})
    assert change.tests == (
        SchemaTest("daily_totals", "customer_id", "unique"),
        SchemaTest("daily_totals", "customer_id", "not_null"),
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
        convert(GROUPED, answers={key: Answer("Yes: customer_id, order_date", ("customer_id",))})


def test_with_no_proposal_the_card_asks_for_the_columns():
    card = _card(convert(NO_KEY), "amounts")
    assert card.question == "Which columns make one row of stg_amounts unique?"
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
    # Without that answer, nothing shows the grain, so there is no proposal.
    no_answer = _card(convert(TWO_KEY_APPEND), "order_lines")
    assert no_answer.question == "Which columns make one row of stg_order_lines unique?"


def test_an_append_answer_to_a_merge_falls_back_to_the_select():
    question = _incremental_question(convert(MERGE_SQL), "dim_c")
    append = answer_for(question, "append")
    card = _card(convert(MERGE_SQL, answers={question.key: append}), "dim_c")
    # The body is `SELECT *`, so the SELECT proposes nothing.
    assert card.question == "Which columns make one row of stg_dim_c unique?"


def test_a_checked_merge_and_a_yes_declare_only_the_unique_test():
    """The checked merge declares the unique test. The Yes of its key card
    says so, and declares no other test: nobody offered not_null there."""
    first = convert(ONE_ID_APPEND)
    question = _incremental_question(first, "revenue_events")
    checked = answer_for(question, "merge_checked", ("order_id",))
    card = _card(convert(ONE_ID_APPEND, answers={question.key: checked}), "revenue_events")
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert "not_null" not in yes.effect
    assert "already declares the test `unique`" in yes.effect
    change = convert(
        ONE_ID_APPEND, answers={question.key: checked, card.key: Answer("Yes: order_id")}
    )
    assert [(t.column, t.test) for t in change.tests] == [("order_id", "unique")]
    assert change.key_unknown == ()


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
    assert sorted(cards) == ["assemble.key.paid", "assemble.key.stg_raw__payments"]
    # The clean copy has its own card. Its SELECT has no GROUP BY, and the
    # team tests no key of raw.payments, so the card proposes no key: one
    # order can have many payments.
    assert (
        cards["assemble.key.stg_raw__payments"].question
        == "Which columns make one row of stg_raw__payments unique?"
    )
    assert cards["assemble.key.stg_raw__payments"].model == "stg_raw__payments"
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


# 5. A key that a team test shows (persona round after S4, finding 4) --------

ITEMS = "CREATE TABLE item_copy AS SELECT item_id, order_id, sku FROM shop.order_items;\n"


def _items_context(keys):
    """guide_shop, with shop.order_items declared and `keys` as its tested columns."""
    ctx = context_for("guide_shop")
    (orders,) = [s for s in ctx.existing_sources if s.table == "orders"]
    items = dataclasses.replace(orders, table="order_items", identifier="order_items")
    return dataclasses.replace(
        ctx,
        existing_sources=(*ctx.existing_sources, items),
        source_keys=tuple(("shop", "order_items", column) for column in keys),
    )


def test_the_card_proposes_the_column_that_a_team_unique_test_checks():
    card = _card(convert(ITEMS, context=_items_context(("item_id",))), "item_copy")
    assert card.question == "Is item_id the key?"
    assert card.plain_reason.startswith("One row for each item_id.")
    assert "a unique test of the team checks item_id" in card.reason
    assert "your team checks that item_id has a different value" in card.plain_reason


def test_with_no_team_test_the_card_proposes_nothing_and_says_why():
    card = _card(convert(ITEMS, context=_items_context(())), "item_copy")
    assert card.question == "Which columns make one row of stg_item_copy unique?"
    assert [o.kind for o in card.options] == ["key_change", "key_unknown"]
    assert "no unique test of the team checks a column that it returns" in card.reason
    assert card.plain_reason.startswith("This tool cannot tell which columns make one row unique.")


# 6. A held Yes names the key it confirms (I2) --------------------------------


def test_the_yes_option_names_the_key_in_its_label_and_its_answer_id():
    card = _card(convert(GROUPED), "daily_totals")
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert yes.label == "Yes: customer_id, order_date"
    assert yes.answer_id == "key_yes:customer_id,order_date"
    assert yes.confirms == ("customer_id", "order_date")


ONE_KEY_GROUPED_APPEND = (
    "INSERT INTO order_lines SELECT order_id, SUM(amount) AS amount FROM stg_lines "
    "GROUP BY order_id;\n"
)


def test_a_held_yes_is_refused_when_another_answer_changes_the_proposal():
    first = convert(ONE_KEY_GROUPED_APPEND)
    card = _card(first, "order_lines")
    yes = {card.key: answer_for(card, "key_yes:order_id")}
    question = _incremental_question(first, "order_lines")
    merge = answer_for(question, "merge", ("order_id", "amount"))

    # Alone, the Yes confirms order_id.
    alone = convert(ONE_KEY_GROUPED_APPEND, answers=yes)
    assert [(t.column, t.test) for t in alone.tests] == [
        ("order_id", "unique"),
        ("order_id", "not_null"),
    ]
    # With the merge answer, the card proposes order_id, amount. The held Yes
    # said yes to order_id, so it confirms nothing and no test is written.
    with pytest.raises(UnofferedAnswerError, match="does not offer 'Yes: order_id'") as refused:
        convert(ONE_KEY_GROUPED_APPEND, answers={**yes, question.key: merge})
    # The refusal names the answer that this run cannot apply, for a caller
    # that holds several answers.
    assert refused.value.key == card.key
    changed = _card(convert(ONE_KEY_GROUPED_APPEND, answers={question.key: merge}), "order_lines")
    assert [o.label for o in changed.options if o.kind == "key_yes"] == ["Yes: order_id, amount"]


# 7. A model with a merge unique_key (ruling S4b-5) ---------------------------

MERGE_ON_ID = (
    "MERGE INTO dim_c AS t USING (SELECT id, region, name FROM raw.c) AS s ON t.id = s.id "
    "WHEN MATCHED THEN UPDATE SET t.name = s.name WHEN NOT MATCHED THEN INSERT (id, region, name) "
    "VALUES (s.id, s.region, s.name);\n"
)


def test_yes_on_a_merge_model_confirms_the_merge_key():
    card = _card(convert(MERGE_ON_ID), "dim_c")
    assert card.question == "Is id the key?"
    change = convert(MERGE_ON_ID, answers={card.key: answer_for(card, "key_yes:id")})
    (model,) = change.models
    assert model.unique_key == ("id",)
    assert [(t.column, t.test) for t in change.tests] == [("id", "unique"), ("id", "not_null")]
    assert change.key_unknown == ()


def test_a_checked_merge_alone_settles_the_key_card_as_known():
    """Replaces the test that pinned the key as unknown after a checked merge.

    The answer "merge on order_id, checked on every run" says that order_id
    is the key. So the key card is settled as a Yes to order_id, and the
    summary does not say that the key is not known. The Yes adds no test to
    the unique test of the checked merge.
    """
    question = _incremental_question(convert(ONE_ID_APPEND), "revenue_events")
    checked = answer_for(question, "merge_checked", ("order_id",))
    change = convert(ONE_ID_APPEND, answers={question.key: checked})
    assert [(t.column, t.test) for t in change.tests] == [("order_id", "unique")]
    assert change.key_unknown == ()
    card = _card(change, "revenue_events")
    assert card.chosen == "Yes: order_id"
    assert "not known" not in card.action
    assert "not known" not in card.reason
    assert "checked on every run" in card.reason
    assert "nobody" not in card.plain_reason.lower()
    assert card.plain_reason.startswith("One row for each order_id.")


def test_an_unchecked_merge_alone_leaves_the_key_unknown():
    question = _incremental_question(convert(ONE_ID_APPEND), "revenue_events")
    merge = answer_for(question, "merge", ("order_id",))
    change = convert(ONE_ID_APPEND, answers={question.key: merge})
    assert change.tests == ()
    assert len(change.key_unknown) == 1


def test_change_it_to_other_columns_on_a_merge_model_is_refused_naming_the_merge_question():
    first = convert(MERGE_ON_ID)
    card = _card(first, "dim_c")
    merge_question = _incremental_question(first, "dim_c")
    with pytest.raises(UnknownAnswerError) as refused:
        convert(MERGE_ON_ID, answers={card.key: answer_for(card, "key_change", ("region",))})
    message = str(refused.value)
    assert merge_question.question in message
    assert "matches new rows on id" in message
    assert "region" in message


def test_change_it_to_the_merge_key_on_a_merge_model_is_accepted():
    card = _card(convert(MERGE_ON_ID), "dim_c")
    change = convert(MERGE_ON_ID, answers={card.key: answer_for(card, "key_change", ("ID",))})
    assert [(t.column, t.test) for t in change.tests] == [("ID", "unique"), ("ID", "not_null")]


def test_i_do_not_know_after_a_checked_merge_is_refused_naming_the_merge_question():
    first = convert(ONE_ID_APPEND)
    question = _incremental_question(first, "revenue_events")
    checked = answer_for(question, "merge_checked", ("order_id",))
    card = _card(convert(ONE_ID_APPEND, answers={question.key: checked}), "revenue_events")
    with pytest.raises(UnknownAnswerError) as refused:
        convert(
            ONE_ID_APPEND,
            answers={question.key: checked, card.key: answer_for(card, "key_unknown")},
        )
    assert question.question in str(refused.value)


def test_change_it_to_other_columns_after_an_append_answer_to_a_merge_is_accepted():
    first = convert(MERGE_ON_ID)
    question = _incremental_question(first, "dim_c")
    append = answer_for(question, "append")
    card = _card(convert(MERGE_ON_ID, answers={question.key: append}), "dim_c")
    change = convert(
        MERGE_ON_ID,
        answers={question.key: append, card.key: answer_for(card, "key_change", ("region",))},
    )
    assert [(t.column, t.test) for t in change.tests] == [
        ("region", "unique"),
        ("region", "not_null"),
    ]


# 8. The test folder of the project -------------------------------------------


def test_the_singular_key_test_goes_to_the_first_test_path_of_the_project():
    ctx = dataclasses.replace(context_for(), test_paths=("checks", "more_checks"))
    card = _card(convert(GROUPED, context=ctx), "daily_totals")
    change = convert(GROUPED, context=ctx, answers={card.key: answer_for(card, card_yes(card))})
    (singular,) = change.singular_tests
    assert singular.path == "checks/daily_totals_key_is_unique.sql"
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert "checks/daily_totals_key_is_unique.sql" in yes.effect


def test_a_key_of_several_columns_with_no_test_path_and_no_dbt_utils_is_refused():
    ctx = dataclasses.replace(context_for(), test_paths=())
    card = _card(convert(GROUPED, context=ctx), "daily_totals")
    with pytest.raises(UnknownAnswerError, match="test-paths"):
        convert(GROUPED, context=ctx, answers={card.key: answer_for(card, card_yes(card))})


def card_yes(card):
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    return yes.answer_id


def test_the_context_reads_the_test_paths_of_the_project():
    assert context_for("jaffle_shop").test_paths == ("tests",)


# 7. Team rule 2 and "I do not know" (persona round 6, X4) ----------------------

FCT = (
    "CREATE TABLE {name} AS SELECT customer_id, count(*) AS n FROM stg_shop__orders "
    "GROUP BY customer_id"
)
RULE = (
    "The team rule for models/marts/marketing asks for a key test on each fct_ and dim_ "
    "model. fct_weekly gets no key test, so it does not follow that rule."
)


def _settled(name: str, answer_id: str, context=None):
    sql = FCT.format(name=name)
    first = _card(convert(sql, project="guide_shop", context=context), name)
    change = convert(
        sql,
        project="guide_shop",
        context=context,
        answers={first.key: answer_for(first, answer_id)},
    )
    return change, _card(change, name)


def test_i_do_not_know_on_a_fct_model_under_the_key_rule_says_that_it_breaks_the_rule():
    change, card = _settled("fct_weekly", "key_unknown")
    assert change.models[0].path == "models/marts/marketing/fct_weekly.sql"
    assert change.key_unknown == ("fct_weekly",)
    assert card.reason.endswith(RULE)
    assert card.plain_reason.endswith(RULE)


def test_a_key_test_under_the_key_rule_says_nothing_of_the_rule():
    change, card = _settled("fct_weekly", "key_yes:customer_id")
    assert change.key_unknown == ()
    assert "team rule" not in card.reason and "team rule" not in card.plain_reason


def test_a_model_that_the_key_rule_does_not_name_says_nothing_of_the_rule():
    # The rule is about fct_ and dim_ models only.
    _change, card = _settled("weekly", "key_unknown")
    assert "team rule" not in card.reason


def test_a_folder_where_the_key_rule_does_not_show_says_nothing_of_the_rule():
    ctx = dataclasses.replace(context_for("guide_shop"), key_rule_folders=())
    _change, card = _settled("fct_weekly", "key_unknown", ctx)
    assert "team rule" not in card.reason


def test_a_key_test_in_a_folder_with_tests_off_gets_a_caution():
    """issue #78: cal-itp/data-infra turns the data tests off outside two folders."""
    key = _card(convert(ONE_ID), "order_amounts").key
    plain = convert(ONE_ID, answers={key: Answer("Yes: order_id")})
    folder = plain.models[0].path.rsplit("/", 1)[0]
    assert not [d for d in plain.decisions if d.key.startswith("assemble.tests_off.")]
    ctx = dataclasses.replace(context_for(), tests_off=(folder,))
    change = convert(ONE_ID, context=ctx, answers={key: Answer("Yes: order_id")})
    (caution,) = [d for d in change.decisions if d.key.startswith("assemble.tests_off.")]
    assert "does not run the key test of order_amounts" in caution.plain_reason
    # No key test, no caution.
    unknown = convert(ONE_ID, context=ctx, answers={key: Answer("I do not know")})
    assert not [d for d in unknown.decisions if d.key.startswith("assemble.tests_off.")]


def test_a_key_from_the_outer_side_of_a_left_join_gets_a_caution():
    """tw_campaign_finance (issue #102): the key came from the joined side of
    a LEFT JOIN, so it was NULL on a row with no match, and not_null failed."""
    sql = (
        "CREATE TABLE totals AS SELECT c.region, COUNT(*) AS orders "
        "FROM raw.orders o LEFT JOIN raw.customers c ON c.id = o.customer_id "
        "GROUP BY c.region"
    )
    card = _card(convert(sql), "totals")
    assert card.question == "Is region the key?"
    assert (
        " CAUTION: region comes from raw.customers, on the outer side of an outer join. "
        "A row with no match there has no region, and the test `not_null` fails."
    ) in card.reason
    assert "CAUTION: region comes from raw.customers." in card.plain_reason


def test_a_key_from_the_kept_side_of_a_left_join_gets_no_caution():
    sql = (
        "CREATE TABLE totals AS SELECT o.customer_id, COUNT(c.id) AS seen "
        "FROM raw.orders o LEFT JOIN raw.customers c ON c.id = o.customer_id "
        "GROUP BY o.customer_id"
    )
    card = _card(convert(sql), "totals")
    assert card.question == "Is customer_id the key?"
    assert "CAUTION" not in card.reason
