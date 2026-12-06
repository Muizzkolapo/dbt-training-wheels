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
import re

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
# DIRECT with a GROUP BY, so that the key card proposes a key (id).
DIRECT_GROUPED = (
    "CREATE TABLE order_names AS "
    "SELECT o.id, MAX(o.amount) AS amount, MAX(c.name) AS name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY o.id"
)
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
    """The model's key is customer_id (its GROUP BY), and customer_id comes
    from the step's user_id. stg_orders does not return user_id, so the reuse
    would remove it."""
    sql = (
        "CREATE TABLE customer_names AS "
        "WITH o AS (SELECT id, user_id FROM raw.orders) "
        "SELECT o.user_id AS customer_id, MAX(c.name) AS name "
        "FROM o JOIN raw.customers AS c ON c.id = o.user_id GROUP BY o.user_id"
    )
    key = "assemble.reuse.customer_names.raw.orders"
    card = _cards(convert(sql, project="three_layers"))[key]

    assert [o.kind for o in card.options] == ["decline"]
    assert card.chosen == "keep the step in the model"
    assert (
        "The tool cannot use stg_orders for this step. stg_orders does not return "
        "user_id, and the key column customer_id of customer_names comes from it." in card.reason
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
        "The tool cannot use stg_orders for this step. stg_orders does not return "
        "status, and your step uses it." in card.reason
    )
    assert "key" not in card.reason.split("The tool cannot use")[1]


def test_a_column_the_team_model_returns_with_another_name_is_named_in_the_reason() -> None:
    """stg_orders returns customer_id as buyer_id. The step uses customer_id.
    The tool does not rename the columns of the step, so the reuse is not
    offered, and the reason names the rename."""
    ctx = _with_team_code(
        "SELECT id, customer_id AS buyer_id, amount FROM {{ source('raw', 'orders') }}"
    )
    card = _cards(convert(UNFILTERED, context=ctx))[KEY]

    assert [o.kind for o in card.options] == ["decline"]
    assert (
        "stg_orders does not return customer_id, and your step uses it. stg_orders returns "
        "customer_id as buyer_id. The tool does not change the column names in your step."
        in card.reason
    )
    assert (
        "Your team's stg_orders does not have the column customer_id. Your team's stg_orders "
        "has it with another name: customer_id as buyer_id." in card.plain_reason
    )


def test_a_column_that_the_step_computes_is_named_as_the_person_s_own() -> None:
    """cal-itp (issue #78): the card said that the team model "does not return"
    two columns that the step itself computes, as if the team model lacked
    them. A reuse removes the step, and the computation with it."""
    sql = (
        "CREATE TABLE order_totals AS "
        "WITH o AS (SELECT id, customer_id, amount * 100 AS cents FROM raw.orders) "
        "SELECT c.name, SUM(o.cents) AS total "
        "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name"
    )
    card = _cards(convert(sql, project="three_layers"))[KEY]

    assert [o.kind for o in card.options] == ["decline"]
    assert (
        "The tool cannot use stg_orders for this step. Your step computes cents, and "
        "order_totals uses it. A reuse removes the step, and cents with it."
    ) in card.reason
    assert "does not return" not in card.reason
    assert "Your SQL makes the column cents in this part." in card.plain_reason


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
    """S4b-5. The model merges on amount, so its key card proposes amount,
    and the key guard reads the same key: a team model that returns id and
    not amount is not offered."""
    from dbtw.core.assemble.keys import known_keys, proposed_key

    no_amount = _with_team_code("select id, customer_id from {{ source('raw', 'orders') }}")
    change = convert(MERGE_ON_AMOUNT, context=no_amount)

    card = _key_card(change, "order_dim")
    assert card.question == "Is amount the key?"
    (draft_model,) = change.models
    proposal = proposed_key(
        draft_model.unique_key, draft_model.body, change.dialect, known_keys(no_amount)
    )
    assert proposal == ("amount",)
    reuse = _cards(change)[MERGE_REUSE]
    assert [o.kind for o in reuse.options] == ["decline"]
    assert "the key column amount of order_dim" in reuse.reason
    # A team model that returns amount is offered.
    offered = _cards(convert(MERGE_ON_AMOUNT, project="three_layers"))[MERGE_REUSE]
    assert [o.answer_id for o in offered.options] == ["accept:stg_orders", "decline"]


def test_a_reuse_answer_keeps_the_key_that_a_held_yes_confirms() -> None:
    """The key card reads the output names of the last SELECT. An accepted
    reuse reads the team model under the alias of the step, so the names and
    the proposal stay the same, and a held Yes stays bound to that key. (A
    proposal that did change would give the Yes another answer id, and the
    held Yes would be refused as not offered: see the I2 tests in test_keys.)"""
    first = convert(DIRECT_GROUPED, project="three_layers")
    card = _key_card(first, "order_names")
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert yes.answer_id == "key_yes:id"
    reuse = _cards(first)[DIRECT_KEY]

    accepted = convert(DIRECT_GROUPED, project="three_layers", answers={reuse.key: _accept(reuse)})
    assert "{{ ref('stg_orders') }}" in _body(accepted, "order_names")
    assert [o.answer_id for o in _key_card(accepted, "order_names").options] == [
        o.answer_id for o in card.options
    ]

    both = convert(
        DIRECT_GROUPED,
        project="three_layers",
        answers={reuse.key: _accept(reuse), card.key: answer_for(card, "key_yes:id")},
    )
    assert [(t.column, t.test) for t in both.tests] == [("id", "unique"), ("id", "not_null")]
    assert _key_card(both, "order_names").chosen == "Yes: id"


# -- Wave-2 review: the key guard reads the final key ------------------------

# The step selects `*` and the model selects `o.*`, so with no answer the
# key card proposes no key. A merge answer on order_ref gives the key.
STAR_INSERT = (
    "INSERT INTO order_facts WITH o AS (SELECT * FROM raw.orders) "
    "SELECT o.*, c.name FROM o JOIN raw.customers AS c ON c.id = o.customer_id;\n"
)
STAR_REUSE = "assemble.reuse.order_facts.raw.orders"


def _incremental(change: ProjectChange) -> Decision:
    (question,) = [d for d in change.decisions if d.question and not d.key.startswith("assemble.")]
    return question


def test_the_key_guard_reads_a_key_that_a_merge_answer_gives() -> None:
    """Wave-2 review I2. The guard runs with the key that the key card shows
    after the incremental answer. stg_orders does not return order_ref, so
    with the merge answer the reuse is not offered."""
    first = convert(STAR_INSERT, project="three_layers")
    assert [o.kind for o in _cards(first)[STAR_REUSE].options] == ["accept", "decline"]
    merge = _incremental(first)

    answered = convert(
        STAR_INSERT,
        project="three_layers",
        answers={merge.key: answer_for(merge, "merge", ("order_ref",))},
    )

    card = _cards(answered)[STAR_REUSE]
    assert [o.kind for o in card.options] == ["decline"]
    assert _key_card(answered, "order_facts").question == "Is order_ref the key?"
    assert "order_ref" in card.reason
    assert "order_ref" in card.plain_reason


def test_a_held_reuse_and_a_merge_answer_that_removes_its_key_are_refused_together() -> None:
    """Wave-2 review I2, both answers in one run: the reuse answer is refused,
    and the refusal names the two questions."""
    from dbtw.core.assemble import UnofferedAnswerError

    first = convert(STAR_INSERT, project="three_layers")
    merge = _incremental(first)
    reuse = _cards(first)[STAR_REUSE]

    with pytest.raises(UnofferedAnswerError) as refusal:
        convert(
            STAR_INSERT,
            project="three_layers",
            answers={
                reuse.key: _accept(reuse),
                merge.key: answer_for(merge, "merge", ("order_ref",)),
            },
        )

    assert refusal.value.key == STAR_REUSE
    assert refusal.value.asked is True
    message = str(refusal.value)
    assert STAR_REUSE in message
    assert merge.key in message
    assert "order_ref" in message


def test_the_key_guard_with_a_merge_answer_and_a_team_model_that_returns_the_key() -> None:
    """The same answer, and a team model that returns order_ref: offered."""
    ctx = _with_team_code(
        "select id, order_ref, customer_id, amount from {{ source('raw', 'orders') }}"
    )
    first = convert(STAR_INSERT, context=ctx)
    merge = _incremental(first)
    reuse = _cards(first)[STAR_REUSE]

    both = convert(
        STAR_INSERT,
        context=ctx,
        answers={
            reuse.key: _accept(reuse),
            merge.key: answer_for(merge, "merge", ("order_ref",)),
        },
    )

    (model,) = both.models
    assert model.unique_key == ("order_ref",)
    assert "{{ ref('stg_orders') }} AS o" in model.body


# -- Wave-2 review: a key column through a star ------------------------------

STAR_MERGE = (
    "MERGE INTO order_facts AS t USING (WITH o AS (SELECT * FROM raw.orders) "
    "SELECT o.*, c.name FROM o JOIN raw.customers AS c ON c.id = o.customer_id) AS s "
    "ON t.order_ref = s.order_ref WHEN MATCHED THEN UPDATE SET t.name = s.name "
    "WHEN NOT MATCHED THEN INSERT (order_ref, name) VALUES (s.order_ref, s.name);\n"
)


def test_a_key_column_through_a_star_that_the_team_model_lacks_is_not_offered() -> None:
    """Wave-2 review I3. The key, order_ref, comes through `o.*`: the tool
    cannot trace it to a named column. stg_orders returns id, customer_id
    and amount, and not order_ref, so the reuse can remove the key."""
    card = _cards(convert(STAR_MERGE, project="three_layers"))[STAR_REUSE]

    assert [o.kind for o in card.options] == ["decline"]
    assert (
        "The tool cannot use stg_orders for this step. It cannot tell if the key "
        "column order_ref of order_facts comes from raw.orders, and stg_orders does not "
        "return order_ref." in card.reason
    )
    assert "order_ref" in card.plain_reason


def test_a_key_column_through_a_star_and_unknown_team_columns_is_not_offered() -> None:
    """6.8.1: when the tool cannot tell, it does not offer."""
    ctx = _with_team_code(
        "select {{ dbt_utils.star(source('raw', 'orders')) }} from {{ source('raw', 'orders') }}"
    )
    card = _cards(convert(STAR_MERGE, context=ctx))[STAR_REUSE]

    assert [o.kind for o in card.options] == ["decline"]
    assert (
        "It cannot tell if the key column order_ref of order_facts comes from raw.orders, "
        "and it cannot tell if stg_orders returns order_ref." in card.reason
    )


def test_a_key_column_through_a_star_that_the_team_model_returns_is_offered() -> None:
    ctx = _with_team_code(
        "select id, order_ref, customer_id, amount from {{ source('raw', 'orders') }}"
    )
    card = _cards(convert(STAR_MERGE, context=ctx))[STAR_REUSE]

    assert [o.kind for o in card.options] == ["accept", "decline"]


# -- Wave-2 review: the guard names only the missing key column --------------


def test_the_key_guard_names_only_the_key_column_that_the_team_model_lacks() -> None:
    """Wave-2 review Minor 2. The key is (customer_id, line_no). stg_orders
    returns customer_id and not line_no: the text names line_no only."""
    sql = (
        "CREATE TABLE order_lines AS "
        "WITH o AS (SELECT customer_id, line_no FROM raw.orders) "
        "SELECT o.customer_id, o.line_no, c.name, COUNT(*) AS n "
        "FROM o JOIN raw.customers AS c ON c.id = o.customer_id "
        "GROUP BY o.customer_id, o.line_no, c.name"
    )
    change = convert(sql, project="three_layers")
    assert _key_card(change, "order_lines").question == "Is customer_id, line_no, name the key?"
    card = _cards(change)["assemble.reuse.order_lines.raw.orders"]

    assert [o.kind for o in card.options] == ["decline"]
    assert (
        "stg_orders does not return line_no, and the key column line_no of order_lines "
        "comes from it." in card.reason
    )
    assert "customer_id" not in card.reason.split("The tool cannot use")[1]


# -- Wave-2 review: row-changing clauses -------------------------------------

SRC = "{{ source('raw', 'orders') }}"
NAMED_STEP = (
    "CREATE TABLE order_names AS WITH o AS (SELECT id, customer_id, amount FROM raw.orders) "
    "SELECT o.id, o.amount, c.name FROM o JOIN raw.customers AS c ON c.id = o.customer_id"
)
NAMED_REUSE = "assemble.reuse.order_names.raw.orders"


def _step_with(clause_sql: str) -> str:
    return (
        f"CREATE TABLE order_names AS WITH o AS ({clause_sql}) "
        "SELECT o.id, o.amount, c.name FROM o JOIN raw.customers AS c ON c.id = o.customer_id"
    )


TEAM_ROWS = {
    "distinct": (
        f"select distinct id, customer_id, amount from {SRC}",
        "CAUTION: stg_orders removes each row that is the same as another row (DISTINCT). "
        "Your step does not use DISTINCT.",
    ),
    "group_by": (
        f"select id, customer_id, amount from {SRC} group by id, customer_id, amount",
        "CAUTION: stg_orders keeps one row for each id, customer_id and amount (GROUP BY). "
        "Your step does not use GROUP BY.",
    ),
    "group_by_aggregate": (
        f"select max(id) as id, customer_id, sum(amount) as amount from {SRC} group by customer_id",
        "CAUTION: stg_orders keeps one row for each customer_id (GROUP BY). "
        "Your step does not use GROUP BY.",
    ),
    "qualify": (
        f"select id, customer_id, amount from {SRC} "
        "qualify row_number() over (partition by customer_id order by id) = 1",
        "CAUTION: stg_orders keeps the row with the lowest id for each customer_id (QUALIFY). "
        "Your step does not use QUALIFY.",
    ),
    "qualify_other": (
        f"select id, customer_id, amount from {SRC} qualify sum(amount) over () > 10",
        "CAUTION: The tool cannot compare the rows of your step and stg_orders, because "
        "stg_orders uses QUALIFY.",
    ),
    "group_by_position": (
        f"select id, customer_id, amount from {SRC} group by 1, 2, 3",
        "CAUTION: The tool cannot compare the rows of your step and stg_orders, because "
        "stg_orders uses GROUP BY.",
    ),
    "having": (
        f"select customer_id, max(id) as id, sum(amount) as amount from {SRC} "
        "group by customer_id having sum(amount) > 0",
        "CAUTION: stg_orders keeps only the groups where `SUM(amount) > 0` (HAVING). "
        "Your step does not use HAVING.",
    ),
    "inner_join": (
        f"select o.id, o.customer_id, o.amount from {SRC} as o "
        "join {{ source('raw', 'customers') }} as c on c.id = o.customer_id",
        "CAUTION: stg_orders keeps only the rows that have a match in raw.customers (JOIN). "
        "Your step does not use JOIN.",
    ),
    "left_join": (
        f"select o.id, o.customer_id, o.amount from {SRC} as o "
        "left join {{ source('raw', 'customers') }} as c on c.id = o.customer_id",
        "CAUTION: The tool cannot compare the rows of your step and stg_orders, because "
        "stg_orders uses LEFT JOIN.",
    ),
    "limit": (
        f"select id, customer_id, amount from {SRC} limit 10",
        "CAUTION: stg_orders keeps only 10 rows (LIMIT). Your step does not use LIMIT.",
    ),
    "union": (
        f"select id, customer_id, amount from {SRC} union all "
        f"select id, customer_id, amount from {SRC}",
        "CAUTION: The tool cannot compare the rows of your step and stg_orders, because "
        "stg_orders uses UNION.",
    ),
}


@pytest.mark.parametrize("name", sorted(TEAM_ROWS))
def test_a_row_changing_clause_of_the_team_model_gives_one_caution(name: str) -> None:
    """Wave-2 review I4: the team model changes the rows, the step does not."""
    code, line = TEAM_ROWS[name]
    card = _cards(convert(NAMED_STEP, context=_with_team_code(code)))[NAMED_REUSE]

    assert line in card.reason
    clause_lines = [
        c for c in card.reason.split(CAUTION)[1:] if re.search(r"\([A-Z ]+\)\.|compare the rows", c)
    ]
    # HAVING comes with its GROUP BY, which is a clause of its own.
    assert len(clause_lines) == (2 if name == "having" else 1), card.reason
    assert card.plain_reason.count(CAUTION) == card.reason.count(CAUTION)


STEP_ROWS = {
    "distinct": (
        "SELECT DISTINCT id, customer_id, amount FROM raw.orders",
        "CAUTION: Your step removes each row that is the same as another row (DISTINCT). "
        "stg_orders does not use DISTINCT.",
    ),
    "group_by": (
        "SELECT id, customer_id, amount FROM raw.orders GROUP BY id, customer_id, amount",
        "CAUTION: Your step keeps one row for each id, customer_id and amount (GROUP BY). "
        "stg_orders does not use GROUP BY.",
    ),
    "qualify": (
        "SELECT id, customer_id, amount FROM raw.orders "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY id) = 1",
        "CAUTION: Your step keeps the row with the lowest id for each customer_id (QUALIFY). "
        "stg_orders does not use QUALIFY.",
    ),
    "having": (
        "SELECT customer_id, MAX(id) AS id, SUM(amount) AS amount FROM raw.orders "
        "GROUP BY customer_id HAVING SUM(amount) > 0",
        "CAUTION: Your step keeps only the groups where `SUM(amount) > 0` (HAVING). "
        "stg_orders does not use HAVING.",
    ),
    "limit": (
        "SELECT id, customer_id, amount FROM raw.orders LIMIT 10",
        "CAUTION: Your step keeps only 10 rows (LIMIT). stg_orders does not use LIMIT.",
    ),
}


@pytest.mark.parametrize("name", sorted(STEP_ROWS))
def test_a_row_changing_clause_of_the_step_gives_one_caution(name: str) -> None:
    """Wave-2 review I4: the step changes the rows, the team model does not.
    A step reads one table, so it has no JOIN and no UNION."""
    step, line = STEP_ROWS[name]
    card = _cards(convert(_step_with(step), project="three_layers"))[NAMED_REUSE]

    assert line in card.reason
    assert line.replace("The tool", "This tool") in card.plain_reason


def test_the_same_row_clause_on_both_sides_gives_no_caution() -> None:
    ctx = _with_team_code(
        f"select id, customer_id, amount from {SRC} "
        "qualify row_number() over (partition by customer_id order by id) = 1"
    )
    step = _step_with(
        "SELECT id, customer_id, amount FROM raw.orders "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY id) = 1"
    )
    card = _cards(convert(step, context=ctx))[NAMED_REUSE]

    assert CAUTION not in card.reason
    assert CAUTION not in card.plain_reason


def test_a_row_clause_that_differs_on_both_sides_names_both_in_one_line() -> None:
    ctx = _with_team_code(
        f"select id, customer_id, amount from {SRC} group by id, customer_id, amount"
    )
    step = _step_with(
        "SELECT id, customer_id, amount FROM raw.orders GROUP BY customer_id, id, amount, id"
    )
    card = _cards(convert(step, context=ctx))[NAMED_REUSE]
    assert CAUTION not in card.reason
    other = _step_with(
        "SELECT MAX(id) AS id, customer_id, SUM(amount) AS amount FROM raw.orders "
        "GROUP BY customer_id"
    )

    card = _cards(convert(other, context=ctx))[NAMED_REUSE]

    assert (
        "CAUTION: stg_orders keeps one row for each id, customer_id and amount (GROUP BY). "
        "Your step keeps one row for each customer_id (GROUP BY)." in card.reason
    )


def test_the_row_clause_cautions_follow_the_ste_rules_and_the_plain_register() -> None:
    from tests.unit.passes.test_plain_register import JARGON
    from tests.unit.test_ste_wording import findings

    texts: list[str] = []
    for code, _line in TEAM_ROWS.values():
        card = _cards(convert(NAMED_STEP, context=_with_team_code(code)))[NAMED_REUSE]
        texts.extend((card.reason, card.plain_reason))
        assert [t for t in JARGON if t in card.plain_reason.lower()] == []
    for step, _line in STEP_ROWS.values():
        card = _cards(convert(_step_with(step), project="three_layers"))[NAMED_REUSE]
        texts.extend((card.reason, card.plain_reason))
    card = _cards(convert(STAR_MERGE, project="three_layers"))[STAR_REUSE]
    texts.extend((card.reason, card.plain_reason))

    assert [f for text in texts for f in findings(text)] == []


# -- Final review I2: the order that picks the kept row -----------------------

FOUR = "id, customer_id, amount, status"


def _order_case(team_tail: str, step_tail: str, *, on: bool = False) -> tuple[str, ProjectContext]:
    distinct = "DISTINCT ON (customer_id) " if on else ""
    team = f"select {distinct}{FOUR} from {SRC} {team_tail}"
    step = _step_with(f"SELECT {distinct}{FOUR} FROM raw.orders {step_tail}")
    return step, _with_team_code(team)


ORDER_CASES = {
    "qualify": (
        "qualify row_number() over (partition by customer_id order by amount desc) = 1",
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY amount ASC) = 1",
        False,
        "CAUTION: stg_orders keeps the row with the highest amount for each customer_id "
        "(QUALIFY). Your step keeps the row with the lowest amount for each customer_id "
        "(QUALIFY).",
    ),
    "distinct_on": (
        "order by customer_id, amount desc",
        "ORDER BY customer_id, amount ASC",
        True,
        "CAUTION: stg_orders keeps the row with the highest amount for each customer_id "
        "(DISTINCT ON). Your step keeps the row with the lowest amount for each customer_id "
        "(DISTINCT ON).",
    ),
    "limit": (
        "order by amount desc limit 10",
        "ORDER BY amount ASC LIMIT 10",
        False,
        "CAUTION: stg_orders keeps only the 10 rows with the highest amount (LIMIT). "
        "Your step keeps only the 10 rows with the lowest amount (LIMIT).",
    ),
}


@pytest.mark.parametrize("name", sorted(ORDER_CASES))
def test_a_different_order_of_the_kept_row_gives_a_caution_that_names_both(name: str) -> None:
    team_tail, step_tail, on, line = ORDER_CASES[name]
    step, ctx = _order_case(team_tail, step_tail, on=on)

    card = _cards(convert(step, context=ctx, dialect="postgres" if on else None))[NAMED_REUSE]

    assert line in card.reason
    assert line in card.plain_reason
    assert card.reason.count(CAUTION) == 1


@pytest.mark.parametrize("name", sorted(ORDER_CASES))
def test_the_same_order_of_the_kept_row_gives_no_caution(name: str) -> None:
    team_tail, step_tail, on, _line = ORDER_CASES[name]
    step, ctx = _order_case(team_tail, team_tail.upper().replace("AMOUNT", "amount"), on=on)
    # The same order, written in another case.
    step = step.replace("CUSTOMER_ID", "customer_id")

    card = _cards(convert(step, context=ctx, dialect="postgres" if on else None))[NAMED_REUSE]

    assert CAUTION not in card.reason
    assert CAUTION not in card.plain_reason


def test_a_window_column_filter_of_the_team_model_gives_a_caution() -> None:
    """Window-based dedup without QUALIFY: a CTE numbers the rows and the
    SELECT keeps `rn = 1`. The WHERE check reads only `rn = 1`, so the window
    is compared too. A step reads one table in one query, so only a team
    model has this form."""
    numbered = (
        "with n as (select {cols}, row_number() over (partition by customer_id "
        "order by amount {direction}) as rn from {src}) select {cols} from n where rn = 1"
    )
    highest = _with_team_code(numbered.format(cols=FOUR, direction="desc", src=SRC))

    card = _cards(convert(NAMED_STEP, context=highest))[NAMED_REUSE]

    assert (
        "CAUTION: stg_orders keeps the row with the highest amount for each customer_id "
        "(a window function). Your step does not use a window function." in card.reason
    )


# -- Final review M2: the key that the key card settles on -------------------

# The team model's columns are unknown (Jinja). With no answer the key card
# proposes no key, so the guard has no key and the reuse is offered.
CHANGE_IT = (
    "CREATE TABLE order_refs AS SELECT o.order_ref, o.amount, c.name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id;\n"
)
CHANGE_IT_REUSE = "assemble.reuse.order_refs.raw.orders"
JINJA_TEAM = (
    "select {{ dbt_utils.star(source('raw', 'orders')) }} from {{ source('raw', 'orders') }}"
)


def test_the_key_guard_reads_the_key_of_a_change_it_answer() -> None:
    ctx = _with_team_code(JINJA_TEAM)
    first = convert(CHANGE_IT, context=ctx)
    assert [o.kind for o in _cards(first)[CHANGE_IT_REUSE].options] == ["accept", "decline"]
    key_card = _key_card(first, "order_refs")

    answered = convert(
        CHANGE_IT,
        context=ctx,
        answers={key_card.key: answer_for(key_card, "key_change", ("order_ref",))},
    )

    card = _cards(answered)[CHANGE_IT_REUSE]
    assert [o.kind for o in card.options] == ["decline"]
    assert "order_ref" in card.reason


def test_a_held_reuse_and_a_change_it_answer_that_it_removes_are_refused_together() -> None:
    from dbtw.core.assemble import UnofferedAnswerError

    ctx = _with_team_code(JINJA_TEAM)
    first = convert(CHANGE_IT, context=ctx)
    key_card = _key_card(first, "order_refs")
    reuse = _cards(first)[CHANGE_IT_REUSE]

    with pytest.raises(UnofferedAnswerError) as refusal:
        convert(
            CHANGE_IT,
            context=ctx,
            answers={
                reuse.key: _accept(reuse),
                key_card.key: answer_for(key_card, "key_change", ("order_ref",)),
            },
        )

    assert refusal.value.key == CHANGE_IT_REUSE
    message = str(refusal.value)
    assert CHANGE_IT_REUSE in message
    assert key_card.key in message
    assert "order_ref" in message


# -- A fixed list inside the step (S4b follow-up) ---------------------------
#
# A CASE list inside a CTE step gets a seed card. An accepted reuse removes
# the step, so the seed card goes away, and a held answer to it goes stale.
# The reuse card says so with a CAUTION before the person accepts.

_CODES = (
    "CASE status WHEN 'a' THEN 'Active' WHEN 'b' THEN 'Blocked' WHEN 'c' THEN 'Closed' "
    "WHEN 'd' THEN 'Deleted' WHEN 'e' THEN 'Expired' END AS status_name"
)
LIST_IN_STEP = (
    "CREATE TABLE order_totals AS "
    f"WITH o AS (SELECT id, customer_id, amount, {_CODES} FROM raw.orders) "
    "SELECT c.name, o.status_name, SUM(o.amount) AS total "
    "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name, o.status_name"
)
LIST_IN_MAIN = (
    "CREATE TABLE order_names AS "
    f"SELECT o.id, o.amount, c.name, {_CODES} FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id"
)
SEED_KEY = "assemble.seed.order_totals.status_name"
_TEAM_WITH_STATUS = (
    f"SELECT id, customer_id, amount, status, {_CODES} FROM {{{{ source('raw', 'orders') }}}}"
)
_LIST_CAUTION = re.compile(r"CAUTION: The step holds the fixed list status_name")


def test_the_reuse_card_warns_that_it_removes_the_seed_card_of_a_list_in_the_step() -> None:
    change = convert(LIST_IN_STEP, context=_with_team_code(_TEAM_WITH_STATUS))
    card = _cards(change)[KEY]
    assert SEED_KEY in {d.key for d in change.decisions}

    assert _LIST_CAUTION.search(card.reason)
    assert "that seed card goes away" in card.reason
    assert "CAUTION: The list status_name is part of this step" in card.plain_reason
    assert "that question goes away" in card.plain_reason


def test_an_accepted_reuse_removes_the_seed_card_that_its_caution_names() -> None:
    """The CAUTION is true: after the reuse, no seed card asks about the list."""
    ctx = _with_team_code(_TEAM_WITH_STATUS)
    card = _cards(convert(LIST_IN_STEP, context=ctx))[KEY]

    change = convert(LIST_IN_STEP, context=ctx, answers={KEY: _accept(card)})

    assert SEED_KEY not in {d.key for d in change.decisions}
    seed = answer_for(
        next(d for d in convert(LIST_IN_STEP, context=ctx).decisions if d.key == SEED_KEY),
        "accept",
    )
    with pytest.raises(UnknownAnswerError):
        convert(LIST_IN_STEP, context=ctx, answers={KEY: _accept(card), SEED_KEY: seed})


def test_a_reuse_card_with_no_list_in_the_step_has_no_list_caution() -> None:
    card = _cards(convert(UNFILTERED, project="three_layers"))[KEY]

    assert "fixed list" not in card.reason
    assert "fixed list" not in card.plain_reason


def test_a_list_in_the_main_select_of_a_direct_step_gets_no_list_caution() -> None:
    """A direct reuse changes only the table that the main SELECT reads: the
    list stays, and so does its seed card."""
    ctx = _with_team_code(_TEAM_WITH_STATUS)
    card = _cards(convert(LIST_IN_MAIN, context=ctx))[DIRECT_KEY]
    assert "fixed list" not in card.reason

    change = convert(LIST_IN_MAIN, context=ctx, answers={DIRECT_KEY: _accept(card)})

    assert "assemble.seed.order_names.status_name" in {d.key for d in change.decisions}


def test_a_project_with_no_seed_folder_gets_no_list_caution() -> None:
    ctx = dataclasses.replace(_with_team_code(_TEAM_WITH_STATUS), seed_paths=())

    change = convert(LIST_IN_STEP, context=ctx)

    assert SEED_KEY not in {d.key for d in change.decisions}
    assert "fixed list" not in _cards(change)[KEY].reason


def test_a_reuse_card_that_offers_no_team_model_gets_no_list_caution() -> None:
    """stg_orders does not return status_name, so the card offers only decline:
    nothing can remove the list."""
    card = _cards(convert(LIST_IN_STEP, project="three_layers"))[KEY]

    assert [o.kind for o in card.options] == ["decline"]
    assert "fixed list" not in card.reason


def test_a_reuse_card_asked_again_for_a_new_key_keeps_the_list_caution() -> None:
    """A "Change it" answer to the key card gives the key `name`, so
    `_recheck_reuses` asks the reuse card again for that key. The CAUTION
    stays on the card asked again."""
    ctx = _with_team_code(_TEAM_WITH_STATUS)
    first = convert(LIST_IN_STEP, context=ctx)
    key_card = next(d for d in first.decisions if d.key == "assemble.key.order_totals")
    change_it = answer_for(key_card, "key_change", ("name",))

    change = convert(LIST_IN_STEP, context=ctx, answers={key_card.key: change_it})

    card = _cards(change)[KEY]
    assert _LIST_CAUTION.search(card.reason)


# -- One raw table, grouped (issue #98) -------------------------------------

# nba-monte-carlo: a GROUP BY over one raw table that a team clean-up model
# already reads. The model is not a clean copy, so it can read the team model.
LONE = (
    "CREATE TABLE status_totals AS "
    "SELECT o.status, SUM(o.amount) AS total FROM raw.orders AS o GROUP BY o.status"
)
LONE_KEY = "assemble.reuse.status_totals.raw.orders"
STAR_TEAM = "SELECT * FROM {{ source('raw', 'orders') }}"


def test_a_grouped_read_of_one_raw_table_is_offered_the_team_model() -> None:
    ctx = _with_team_code(STAR_TEAM)
    card = _cards(convert(LONE, context=ctx))[LONE_KEY]

    # stg_orders selects every column of raw.orders, so it returns status and
    # amount, and the key column status.
    assert [o.kind for o in card.options] == ["accept", "decline"]
    assert card.chosen == "keep the step in the model"

    accepted = convert(LONE, context=ctx, answers={LONE_KEY: _accept(card)})
    body = _body(accepted, "status_totals")
    assert "FROM {{ ref('stg_orders') }} AS o" in body
    assert "raw.orders" not in body and "source(" not in body


def test_a_read_of_one_raw_table_that_keeps_each_row_gets_no_card() -> None:
    """Such a model is itself a clean copy of the table."""
    sql = "CREATE TABLE order_copy AS SELECT o.id, o.amount FROM raw.orders AS o"
    assert _cards(convert(sql, context=_with_team_code(STAR_TEAM))) == {}


def test_a_grouped_read_of_one_raw_table_gets_no_clean_copy_card() -> None:
    change = convert(LONE.replace("raw.orders", "raw.refunds"), project="three_layers")
    assert not [d for d in change.decisions if d.key.startswith("assemble.clean_copy.")]


def test_a_star_that_leaves_out_a_column_does_not_return_every_column() -> None:
    ctx = _with_team_code("SELECT * EXCLUDE (status) FROM {{ source('raw', 'orders') }}")
    card = _cards(convert(LONE, context=ctx, dialect="duckdb"))[LONE_KEY]
    assert [o.kind for o in card.options] == ["decline"]
