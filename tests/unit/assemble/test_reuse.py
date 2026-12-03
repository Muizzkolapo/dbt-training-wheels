"""The reuse card: "Use your team's <model>?" (spec 6.8.1, 6.8.2, 6.8.6, 16.2 page 6).

For each step whose raw table a team clean-up model already reads, the engine
asks one tier-2 question. Accept removes the step, and the model reads the
team model with ref(). Decline is the default and changes nothing.

The reuse check compares the step with the team model: the WHERE filters and
the expression of each column that the step uses. Each difference is one
CAUTION line. The key guard does not offer a team model that does not return
a column that the model's key comes from.
"""

from __future__ import annotations

import dataclasses

import pytest
from tests.unit.assemble.helpers import FIXTURES, context_for, convert

from dbtw.core.assemble import ProjectChange
from dbtw.core.assemble.assembler import UnknownAnswerError
from dbtw.core.context import ModelInfo, ProjectContext
from dbtw.core.passes import Answer, Decision, answer_for

# three_layers: stg_orders (models/staging, a clean-up folder) is
# `SELECT id, customer_id, amount FROM {{ source('raw', 'orders') }}`.
# Its rows are all the rows of raw.orders: it has no filter.
FILTERED = (
    "CREATE TABLE order_totals AS "
    "WITH o AS (SELECT * FROM raw.orders WHERE status <> 'deleted') "
    "SELECT c.name, SUM(o.amount) AS total "
    "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name"
)
KEY = "assemble.reuse.order_totals.raw.orders"
UNFILTERED = (
    "CREATE TABLE order_totals AS "
    "WITH o AS (SELECT id, customer_id, amount FROM raw.orders) "
    "SELECT c.name, SUM(o.amount) AS total "
    "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name"
)
DIRECT = (
    "CREATE TABLE order_names AS "
    "SELECT o.id, o.amount, c.name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id"
)
DIRECT_KEY = "assemble.reuse.order_names.raw.orders"
CAUTION = "CAUTION:"


def _cards(change: ProjectChange) -> dict[str, Decision]:
    return {d.key: d for d in change.decisions if d.key.startswith("assemble.reuse.")}


def _with_team_code(code: str, project: str = "three_layers") -> ProjectContext:
    """The context of `project`, with the code of stg_orders replaced by `code`."""
    ctx = context_for(project)
    models = tuple(
        dataclasses.replace(m, raw_code=code) if m.name == "stg_orders" else m
        for m in ctx.existing_models
    )
    return dataclasses.replace(ctx, existing_models=models)


def _with_model(ctx: ProjectContext, model: ModelInfo) -> ProjectContext:
    return dataclasses.replace(ctx, existing_models=(*ctx.existing_models, model))


def _accept(card: Decision, team: str = "stg_orders") -> Answer:
    return answer_for(card, f"accept:{team}")


def _body(change: ProjectChange, name: str) -> str:
    (model,) = [m for m in change.models if m.name == name]
    return model.body


# -- The card ---------------------------------------------------------------


def test_the_card_asks_use_your_teams_model_with_decline_as_the_default() -> None:
    card = _cards(convert(FILTERED, project="three_layers"))[KEY]

    assert card.tier == 2
    assert card.model == "order_totals"
    assert card.question == "Use your team's stg_orders?"
    assert card.plain_question == "Use your team's stg_orders?"
    assert [(o.label, o.kind) for o in card.options] == [
        ("reuse stg_orders", "accept"),
        ("keep the step in the model", "decline"),
    ]
    assert card.chosen == "keep the step in the model"
    assert card.subject is not None and card.subject.table == "raw.orders"
    assert card.action == "kept the read of raw.orders inside order_totals"
    assert "ref('stg_orders')" in card.reason
    # The plain register teaches "reuse": one clean copy for each raw table.
    assert "reuse" in card.plain_reason
    assert "one clean copy" in card.plain_reason
    assert "ref(" not in card.plain_reason


def test_no_card_for_a_table_that_no_team_clean_up_model_reads() -> None:
    cards = _cards(convert(FILTERED, project="three_layers"))

    assert "assemble.reuse.order_totals.raw.customers" not in cards


def test_a_step_never_has_both_a_reuse_card_and_a_clean_copy_card() -> None:
    change = convert(FILTERED, project="three_layers")
    keys = {d.key for d in change.decisions if d.question}

    assert KEY in keys
    assert "assemble.clean_copy.order_totals.raw.orders" not in keys
    # The other step, raw.customers, has no team model and gets a clean copy card.
    assert "assemble.clean_copy.order_totals.raw.customers" in keys
    assert "assemble.reuse.order_totals.raw.customers" not in keys


def test_no_clean_copy_card_when_the_team_model_has_another_name() -> None:
    """The clean copy would be named stg_orders. With the team model named
    orders_clean, that name is free, so only the reuse rule stops the card."""
    ctx = context_for("three_layers")
    renamed = tuple(
        dataclasses.replace(m, name="orders_clean") if m.name == "stg_orders" else m
        for m in ctx.existing_models
    )
    change = convert(FILTERED, context=dataclasses.replace(ctx, existing_models=renamed))
    keys = {d.key for d in change.decisions if d.question}

    assert KEY in keys
    assert "assemble.clean_copy.order_totals.raw.orders" not in keys


def test_a_model_that_reads_only_the_source_is_a_clean_up_model_in_any_folder() -> None:
    ctx = context_for("three_layers")
    moved = tuple(
        dataclasses.replace(m, layer="models/marts") if m.name == "stg_orders" else m
        for m in ctx.existing_models
    )
    change = convert(FILTERED, context=dataclasses.replace(ctx, existing_models=moved))

    assert _cards(change)[KEY].question == "Use your team's stg_orders?"


def test_a_model_outside_a_clean_up_folder_that_also_reads_a_model_is_not_offered() -> None:
    ctx = context_for("three_layers")
    joined = tuple(
        dataclasses.replace(m, layer="models/marts", reads_models=("int_orders_joined",))
        if m.name == "stg_orders"
        else m
        for m in ctx.existing_models
    )
    change = convert(FILTERED, context=dataclasses.replace(ctx, existing_models=joined))

    assert KEY not in _cards(change)


def test_two_steps_of_one_model_that_read_one_table_get_no_card() -> None:
    """The key names the model and the table, so two such steps would share one key."""
    sql = (
        "CREATE TABLE twice AS "
        "WITH a AS (SELECT id FROM raw.orders), b AS (SELECT amount FROM raw.orders) "
        "SELECT a.id, b.amount FROM a JOIN b ON b.amount = a.id"
    )

    assert _cards(convert(sql, project="three_layers")) == {}


def test_two_steps_of_one_model_that_read_one_table_get_a_record_that_says_why() -> None:
    from tests.unit.passes.test_plain_register import JARGON
    from tests.unit.test_ste_wording import findings

    sql = (
        "CREATE TABLE twice AS "
        "WITH a AS (SELECT id FROM raw.orders), b AS (SELECT amount FROM raw.orders) "
        "SELECT a.id, b.amount FROM a JOIN b ON b.amount = a.id"
    )
    change = convert(sql, project="three_layers")

    records = {
        d.key: d for d in change.decisions if d.key.startswith("assemble.reuse_not_offered.")
    }
    (record,) = records.values()
    assert record.key == "assemble.reuse_not_offered.twice.raw.orders"
    assert record.tier == 1
    assert record.question == ""
    assert "stg_orders" in record.reason
    assert "2 steps" in record.reason
    assert "raw.orders" in record.plain_reason
    assert "stg_orders" in record.plain_reason
    assert record.plain_reason != record.reason
    assert findings(record.reason) == []
    assert findings(record.plain_reason) == []
    assert [t for t in JARGON if t in record.plain_reason.lower()] == []
    # The team already has a clean copy, so no clean-copy record is given
    # for the table either: the reuse record is the one reason.
    assert not [d.key for d in change.decisions if "clean_copy_not_offered" in d.key]


def test_a_step_with_a_reuse_card_has_no_reuse_record() -> None:
    change = convert(UNFILTERED, project="three_layers")
    assert KEY in _cards(change)
    assert not [d.key for d in change.decisions if "reuse_not_offered" in d.key]


# -- Accept -----------------------------------------------------------------


def test_accept_removes_the_cte_and_reads_the_team_model_under_its_name() -> None:
    card = _cards(convert(UNFILTERED, project="three_layers"))[KEY]

    accepted = convert(UNFILTERED, project="three_layers", answers={KEY: _accept(card)})
    body = _body(accepted, "order_totals")

    assert "o AS (" not in body
    assert "raw.orders" not in body
    assert "{{ ref('stg_orders') }} AS o" in body
    assert "stg_orders" not in [m.name for m in accepted.models]
    (answered,) = _cards(accepted).values()
    assert answered.chosen == "reuse stg_orders"
    assert answered.action == "order_totals reads stg_orders in place of its read of raw.orders"


def test_accept_of_a_direct_read_keeps_the_alias() -> None:
    card = _cards(convert(DIRECT, project="three_layers"))[DIRECT_KEY]

    accepted = convert(DIRECT, project="three_layers", answers={DIRECT_KEY: _accept(card)})
    body = _body(accepted, "order_names")

    assert "FROM {{ ref('stg_orders') }} AS o" in body
    assert "raw.orders" not in body


def test_decline_changes_nothing() -> None:
    pristine = convert(UNFILTERED, project="three_layers")
    card = _cards(pristine)[KEY]

    declined = convert(
        UNFILTERED, project="three_layers", answers={KEY: answer_for(card, "decline")}
    )

    assert [m.body for m in declined.models] == [m.body for m in pristine.models]


# -- The reuse check (6.8.2) ------------------------------------------------


def test_reuse_check_names_filter_difference() -> None:
    """Review Focus 1. The step removes deleted orders. stg_orders keeps them."""
    card = _cards(convert(FILTERED, project="three_layers"))[KEY]

    line = (
        "CAUTION: Your step keeps only rows where `status <> 'deleted'`. "
        "stg_orders keeps all of them."
    )
    assert line in card.reason
    assert line in card.plain_reason
    assert card.reason.count(CAUTION) == 1
    # A difference does not stop the reuse: the person decides.
    assert [o.kind for o in card.options] == ["accept", "decline"]


def test_a_filter_only_the_team_model_has_is_named_too() -> None:
    ctx = _with_team_code(
        "SELECT id, customer_id, amount FROM {{ source('raw', 'orders') }} WHERE amount > 0"
    )
    card = _cards(convert(UNFILTERED, context=ctx))[KEY]

    assert (
        "CAUTION: stg_orders keeps only rows where `amount > 0`. Your step keeps all of them."
        in card.reason
    )
    assert card.reason.count(CAUTION) == 1


def test_the_same_filters_give_no_caution() -> None:
    """Written in another case, with other qualifiers and in another order."""
    ctx = _with_team_code(
        "select id, customer_id, amount from {{ source('raw', 'orders') }} as src "
        "where src.amount > 0 and STATUS <> 'deleted'"
    )
    sql = (
        "CREATE TABLE order_totals AS "
        "WITH o AS (SELECT id, customer_id, amount FROM raw.orders AS r "
        "WHERE r.status <> 'deleted' AND (amount > 0)) "
        "SELECT c.name, SUM(o.amount) AS total "
        "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name"
    )
    card = _cards(convert(sql, context=ctx))[KEY]

    assert CAUTION not in card.reason
    assert CAUTION not in card.plain_reason


def test_no_difference_gives_no_caution() -> None:
    card = _cards(convert(UNFILTERED, project="three_layers"))[KEY]

    assert CAUTION not in card.reason
    assert CAUTION not in card.plain_reason


def test_a_column_that_the_team_model_computes_in_another_way_is_named() -> None:
    ctx = _with_team_code(
        "SELECT id, customer_id, amount / 100 AS amount FROM {{ source('raw', 'orders') }}"
    )
    card = _cards(convert(UNFILTERED, context=ctx))[KEY]

    assert (
        "CAUTION: Your step reads amount as it is in raw.orders. "
        "stg_orders computes amount as `amount / 100`." in card.reason
    )
    assert card.reason.count(CAUTION) == 1


def test_a_column_computed_through_a_team_cte_is_compared_with_its_definition() -> None:
    """The usual staging shape: a `renamed` CTE, then `select * from renamed`."""
    ctx = _with_team_code(
        "with source as (select * from {{ source('raw', 'orders') }}), "
        "renamed as (select id, customer_id, cast(amount as int) as amount from source) "
        "select * from renamed"
    )
    card = _cards(convert(UNFILTERED, context=ctx))[KEY]

    assert "stg_orders computes amount as `CAST(amount AS INT)`." in card.reason
    assert card.reason.count(CAUTION) == 1


def test_jinja_that_is_not_ref_or_source_gives_the_cannot_compare_caution() -> None:
    ctx = _with_team_code(
        "{{ config(materialized='view') }}\n"
        "SELECT id, customer_id, amount FROM {{ source('raw', 'orders') }} WHERE amount > 0"
    )
    card = _cards(convert(FILTERED, context=ctx))[KEY]

    assert (
        "CAUTION: The tool cannot compare your step with stg_orders, because stg_orders "
        "uses Jinja that the tool does not read." in card.reason
    )
    assert card.reason.count(CAUTION) == 1
    assert "jinja" not in card.plain_reason.lower()
    assert card.plain_reason.count(CAUTION) == 1
    assert "keeps only rows" not in card.reason


# -- The key guard (6.8.1) and the column guard -----------------------------


def test_the_key_guard_does_not_offer_a_team_model_without_the_key_column() -> None:
    """The model's key is customer_id, and customer_id comes from the step's
    user_id. stg_orders does not return user_id, so the reuse would remove it."""
    sql = (
        "CREATE TABLE customer_names AS "
        "WITH o AS (SELECT id, user_id FROM raw.orders) "
        "SELECT o.user_id AS customer_id, c.name "
        "FROM o JOIN raw.customers AS c ON c.id = o.user_id"
    )
    key = "assemble.reuse.customer_names.raw.orders"
    card = _cards(convert(sql, project="three_layers"))[key]

    assert [o.kind for o in card.options] == ["decline"]
    assert card.chosen == "keep the step in the model"
    assert (
        "This conversion cannot use stg_orders for this step. stg_orders does not return "
        "user_id, and the key of customer_names (customer_id) comes from it." in card.reason
    )
    assert "user_id" in card.plain_reason
    with pytest.raises(UnknownAnswerError, match="does not offer"):
        convert(sql, project="three_layers", answers={key: Answer(label="reuse stg_orders")})


def test_the_key_guard_passes_when_the_team_model_returns_the_key_column() -> None:
    sql = (
        "CREATE TABLE customer_names AS "
        "WITH o AS (SELECT id, customer_id FROM raw.orders) "
        "SELECT o.customer_id, c.name FROM o JOIN raw.customers AS c ON c.id = o.customer_id"
    )
    card = _cards(convert(sql, project="three_layers"))["assemble.reuse.customer_names.raw.orders"]

    assert [o.kind for o in card.options] == ["accept", "decline"]


def test_a_column_the_step_uses_and_the_team_model_lacks_stops_the_offer() -> None:
    """The key, note_id, comes from raw.notes. The step still uses status."""
    sql = (
        "CREATE TABLE order_notes AS "
        "WITH o AS (SELECT id, status FROM raw.orders) "
        "SELECT o.id, o.status, n.note_id FROM o JOIN raw.notes AS n ON n.order_id = o.id"
    )
    card = _cards(convert(sql, project="three_layers"))["assemble.reuse.order_notes.raw.orders"]

    assert [o.kind for o in card.options] == ["decline"]
    assert (
        "This conversion cannot use stg_orders for this step. stg_orders does not return "
        "status, and your step uses it." in card.reason
    )
    assert "key" not in card.reason.split("This conversion cannot use")[1]


def test_a_star_step_is_checked_against_the_columns_the_model_uses_from_it() -> None:
    """FILTERED's step is `SELECT *`. The model uses amount and customer_id from
    it, and stg_orders returns both, so the reuse is offered."""
    card = _cards(convert(FILTERED, project="three_layers"))[KEY]

    assert "does not return" not in card.reason


# -- Two team clean-up models -----------------------------------------------


def _two_team_models() -> ProjectContext:
    ctx = context_for("three_layers")
    return _with_model(
        ctx,
        ModelInfo(
            name="stg_orders_kept",
            path="models/staging/stg_orders_kept.sql",
            layer="models/staging",
            reads_sources=(("raw", "orders"),),
            reads_models=(),
            raw_code="SELECT id, customer_id, amount FROM {{ source('raw', 'orders') }}",
            columns=(),
        ),
    )


def test_two_team_clean_up_models_give_one_card_that_offers_each() -> None:
    card = _cards(convert(UNFILTERED, context=_two_team_models()))[KEY]

    assert card.question == "Use your team's stg_orders or stg_orders_kept?"
    assert [(o.label, o.answer_id) for o in card.options] == [
        ("reuse stg_orders", "accept:stg_orders"),
        ("reuse stg_orders_kept", "accept:stg_orders_kept"),
        ("keep the step in the model", "decline"),
    ]
    assert "stg_orders and stg_orders_kept" in card.reason


def test_accepting_one_of_two_team_models_reads_that_one() -> None:
    ctx = _two_team_models()
    card = _cards(convert(UNFILTERED, context=ctx))[KEY]

    accepted = convert(UNFILTERED, context=ctx, answers={KEY: _accept(card, "stg_orders_kept")})

    assert "{{ ref('stg_orders_kept') }} AS o" in _body(accepted, "order_totals")


# -- A held answer whose team model is gone (Review Focus 6) ----------------


def test_a_held_reuse_answer_whose_team_model_is_gone_is_refused_as_unknown() -> None:
    card = _cards(convert(UNFILTERED, project="three_layers"))[KEY]
    answer = _accept(card)
    ctx = context_for("three_layers")
    gone = dataclasses.replace(
        ctx, existing_models=tuple(m for m in ctx.existing_models if m.name != "stg_orders")
    )

    with pytest.raises(UnknownAnswerError, match=f"no question with key {KEY}"):
        convert(UNFILTERED, context=gone, answers={KEY: answer})


def test_a_held_answer_for_one_of_two_team_models_is_stale_when_that_one_is_gone() -> None:
    ctx = _two_team_models()
    card = _cards(convert(UNFILTERED, context=ctx))[KEY]
    answer = _accept(card, "stg_orders_kept")
    one_left = context_for("three_layers")

    with pytest.raises(UnknownAnswerError, match="does not offer 'reuse stg_orders_kept'"):
        convert(UNFILTERED, context=one_left, answers={KEY: answer})


# -- The golden step scripts ------------------------------------------------


def test_guide_shop_offers_stg_shop_orders_for_the_orders_step_but_not_its_id() -> None:
    """cte_steps.sql: the CTE `orders` selects id, customer_id and amount from
    shop.orders, where status <> 'deleted'. stg_shop__orders calls id order_id."""
    sql = (FIXTURES / "sql_steps" / "cte_steps.sql").read_text(encoding="utf-8")
    card = _cards(convert(sql, project="guide_shop"))["assemble.reuse.customer_revenue.shop.orders"]

    assert card.question == "Use your team's stg_shop__orders?"
    assert [o.kind for o in card.options] == ["decline"]
    assert "stg_shop__orders does not return id, and your step uses it." in card.reason


# -- Wording ----------------------------------------------------------------


def _every_card_text() -> list[str]:
    """The text of the cards that the STE sweep of test_ste_wording does not reach:
    two team models, Jinja, a computed column, and an accepted card."""
    jinja = _with_team_code(
        "{{ config(materialized='view') }}\nSELECT id FROM {{ source('raw', 'orders') }}"
    )
    computed = _with_team_code(
        "SELECT id, customer_id, amount / 100 AS amount FROM {{ source('raw', 'orders') }} "
        "WHERE amount > 0"
    )
    changes = [
        convert(UNFILTERED, context=_two_team_models()),
        convert(FILTERED, context=jinja),
        convert(UNFILTERED, context=computed),
        convert(DIRECT, project="three_layers"),
    ]
    card = _cards(changes[-1])[DIRECT_KEY]
    changes.append(convert(DIRECT, project="three_layers", answers={DIRECT_KEY: _accept(card)}))
    texts: list[str] = []
    for change in changes:
        for decision in _cards(change).values():
            texts.extend(
                (decision.reason, decision.plain_reason, decision.question, decision.action)
            )
            for option in decision.options:
                texts.extend((option.effect, option.plain))
    return texts


def test_every_card_text_follows_the_structural_rules_of_ste() -> None:
    from tests.unit.test_ste_wording import findings

    texts = _every_card_text()

    assert len(texts) > 20
    assert [f for text in texts for f in findings(text)] == []


def test_the_plain_register_uses_no_dbt_vocabulary() -> None:
    from tests.unit.passes.test_plain_register import JARGON

    plain: list[str] = []
    for change in (
        convert(FILTERED, project="three_layers"),
        convert(
            FILTERED,
            context=_with_team_code(
                "{{ config(materialized='view') }}\nSELECT id FROM {{ source('raw', 'orders') }}"
            ),
        ),
        convert(UNFILTERED, context=_two_team_models()),
    ):
        for decision in _cards(change).values():
            plain.extend(o.plain for o in decision.options)
            plain.append(decision.plain_reason)

    assert [(term, text) for text in plain for term in JARGON if term in text.lower()] == []


# -- The reuse card and the key card ------------------------------------------

MERGE_ON_AMOUNT = (
    "MERGE INTO order_dim AS t USING (SELECT o.id, o.amount, c.name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id) AS s ON t.amount = s.amount "
    "WHEN MATCHED THEN UPDATE SET t.name = s.name "
    "WHEN NOT MATCHED THEN INSERT (id, amount, name) VALUES (s.id, s.amount, s.name);\n"
)
MERGE_REUSE = "assemble.reuse.order_dim.raw.orders"


def _key_card(change: ProjectChange, draft: str) -> Decision:
    (card,) = [d for d in change.decisions if d.key == f"assemble.key.{draft}"]
    return card


def test_the_key_guard_of_a_merge_model_reads_the_key_that_its_key_card_shows() -> None:
    """S4b-5 and S4b-4 meet here. The body has a column named id, so the
    `id` rule alone proposes id. But the model merges on amount, so its key
    card proposes amount, and the key guard reads the same key: a team
    model that returns id and not amount is not offered."""
    from dbtw.core.assemble.keys import proposed_key

    no_amount = _with_team_code("select id, customer_id from {{ source('raw', 'orders') }}")
    change = convert(MERGE_ON_AMOUNT, context=no_amount)

    card = _key_card(change, "order_dim")
    assert card.question == "Is amount the key?"
    (draft_model,) = change.models
    assert proposed_key(draft_model.unique_key, draft_model.body, change.dialect) == ("amount",)
    reuse = _cards(change)[MERGE_REUSE]
    assert [o.kind for o in reuse.options] == ["decline"]
    assert "the key of order_dim (amount)" in reuse.reason
    # A team model that returns amount is offered.
    offered = _cards(convert(MERGE_ON_AMOUNT, project="three_layers"))[MERGE_REUSE]
    assert [o.answer_id for o in offered.options] == ["accept:stg_orders", "decline"]


def test_a_reuse_answer_keeps_the_key_that_a_held_yes_confirms() -> None:
    """The key card reads the output names of the last SELECT. An accepted
    reuse reads the team model under the alias of the step, so the names and
    the proposal stay the same, and a held Yes stays bound to that key. (A
    proposal that did change would give the Yes another answer id, and the
    held Yes would be refused as not offered: see the I2 tests in test_keys.)"""
    first = convert(DIRECT, project="three_layers")
    card = _key_card(first, "order_names")
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert yes.answer_id == "key_yes:id"
    reuse = _cards(first)[DIRECT_KEY]

    accepted = convert(DIRECT, project="three_layers", answers={reuse.key: _accept(reuse)})
    assert "{{ ref('stg_orders') }}" in _body(accepted, "order_names")
    assert [o.answer_id for o in _key_card(accepted, "order_names").options] == [
        o.answer_id for o in card.options
    ]

    both = convert(
        DIRECT,
        project="three_layers",
        answers={reuse.key: _accept(reuse), card.key: answer_for(card, "key_yes:id")},
    )
    assert [(t.column, t.test) for t in both.tests] == [("id", "unique"), ("id", "not_null")]
    assert _key_card(both, "order_names").chosen == "Yes: id"
