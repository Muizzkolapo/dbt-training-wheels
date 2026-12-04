"""Each sentence that the engine writes is true of the model that it describes.

Browser testers read the walk over the demo script (`dbtw-demo/nightly.sql`)
and found sentences that the files beside them contradict: a model that joins
two raw tables placed in staging, which the glossary says uses no joins; a
layer option that promises a table for an ephemeral model; a unique key
spelled one way in a Decision and another way in the config. Each test below
reads one of those sentences against the model that came out.
"""

from __future__ import annotations

import dataclasses

import pytest
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble import UnknownAnswerError
from dbtw.core.context import LayerInfo
from dbtw.core.emit.render import render_model
from dbtw.core.passes import Answer, Decision, answer_for
from dbtw.core.passes.types import merge_option, verify_option

THREE = "three_layers"

# The demo script. revenue_events joins two raw tables, and revenue_daily
# reads revenue_events.
NIGHTLY = (
    "INSERT INTO revenue_events\n"
    "SELECT o.order_id, c.name AS customer_name, o.amount, o.order_date\n"
    "FROM analytics.orders AS o\n"
    "JOIN analytics.dim_customers AS c ON c.customer_id = o.customer_id\n"
    "WHERE o.order_date >= '2024-01-01';\n"
    "TRUNCATE TABLE revenue_daily;\n"
    "INSERT INTO revenue_daily (day, total)\n"
    "SELECT order_date, SUM(amount) FROM revenue_events GROUP BY order_date;\n"
    "GRANT SELECT ON revenue_events TO analyst;\n"
)
# Two raw tables joined, and nothing reads the result.
JOINED_ALONE = (
    "INSERT INTO revenue_events SELECT o.order_id, c.name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id;\n"
)
# One raw table, and a model that reads the first one.
CHAIN = (
    "INSERT INTO revenue_events SELECT order_id, amount FROM raw_orders;\n"
    "CREATE TABLE revenue_daily AS SELECT order_id, SUM(amount) AS total "
    "FROM revenue_events GROUP BY order_id;\n"
    "GRANT SELECT ON revenue_daily TO analyst;\n"
)
ONE_APPEND = "INSERT INTO revenue_events SELECT order_id, amount FROM stg_orders;\n"


def _layer(change, name: str) -> Decision:  # type: ignore[no-untyped-def]
    (decision,) = [d for d in change.decisions if d.key == f"assemble.layer.{name}"]
    return decision


def _model(change, ending: str):  # type: ignore[no-untyped-def]
    (model,) = [m for m in change.models if m.name.endswith(ending)]
    return model


def _incremental_question(change, table: str) -> Decision:  # type: ignore[no-untyped-def]
    (decision,) = [
        d
        for d in change.decisions
        if d.question and d.key.startswith("tier2.") and table in d.action
    ]
    return decision


# --- 1. a model that joins raw tables is not a staging model


def test_a_model_that_reads_two_raw_tables_is_not_placed_in_staging() -> None:
    change = convert(NIGHTLY, project=THREE)

    events = _model(change, "revenue_events")
    assert events.layer != "staging", "the glossary says a staging model uses no joins"
    question = _layer(change, "revenue_events")
    assert question.question, "the placement is a guess, so it is asked"
    assert [o.folder for o in question.options] == ["models/intermediate", "models/marts"]
    # revenue_daily reads it, so the proposal is the middle of the chain.
    assert question.chosen == "put it in models/intermediate/"
    assert events.layer == "intermediate"


def test_a_joined_model_that_nothing_reads_is_proposed_for_the_end_folder_and_asked() -> None:
    change = convert(JOINED_ALONE, project=THREE)

    question = _layer(change, "revenue_events")
    assert question.chosen == "put it in models/marts/"
    assert _model(change, "revenue_events").layer == "marts"


def test_a_model_that_reads_one_raw_table_stays_in_staging_without_a_question() -> None:
    change = convert(CHAIN, project=THREE)

    assert _model(change, "revenue_events").layer == "staging"
    assert not [d for d in change.decisions if d.key == "assemble.layer.revenue_events"]


def test_every_staging_model_reads_at_most_one_table() -> None:
    """The engine and the glossary agree: a staging model tidies one table."""
    for sql in (NIGHTLY, JOINED_ALONE, CHAIN):
        change = convert(sql, project=THREE)
        for model in change.models:
            if model.layer == "staging":
                assert model.body.count("source(") + model.body.count("ref(") <= 1, model.body


# --- 2. the layer question says the rule that applied to this model


def test_the_layer_plain_reason_names_only_the_rule_that_applied() -> None:
    change = convert(NIGHTLY, project=THREE)

    daily = _layer(change, "revenue_daily").plain_reason
    events = _layer(change, "revenue_events").plain_reason

    for plain in (daily, events):
        assert "or something here reads it" not in plain, plain
        assert "or it reads nothing" not in plain, plain
    assert "Nothing here reads revenue_daily." in daily, daily
    assert "revenue_daily reads other models from this conversion." in daily, daily
    assert "revenue_events combines 2 tables from outside this conversion." in events, events
    assert "Other models here read revenue_events." in events, events


def test_the_layer_reason_names_only_the_rule_that_applied() -> None:
    change = convert(NIGHTLY, project=THREE)

    daily = _layer(change, "revenue_daily").reason
    events = _layer(change, "revenue_events").reason

    assert "A model that other models read is intermediate" not in daily
    assert "no model of this conversion reads revenue_daily" in daily, daily
    assert "revenue_events reads 2 tables that this conversion does not build" in events
    assert "is not a clean-up model" in events, events


# --- 4. and 5. a layer option describes the materialization the model takes


def test_a_layer_option_for_an_ephemeral_model_promises_no_table() -> None:
    change = convert(CHAIN, project=THREE, materializations={"revenue_daily": "ephemeral"})

    question = _layer(change, "revenue_daily")
    for option in question.options:
        assert "materialized as ephemeral" in option.effect, option.effect
        assert "The table is a promise" not in option.plain, option.plain
        assert "This table is not" not in option.plain, option.plain
        assert "no table or view" in option.plain, option.plain


def test_a_layer_option_for_a_view_says_view() -> None:
    change = convert(CHAIN, project=THREE, materializations={"revenue_daily": "view"})

    for option in _layer(change, "revenue_daily").options:
        assert "view" in option.plain, option.plain
        assert "table" not in option.plain, option.plain


def test_the_middle_folder_option_uses_the_detected_default_of_that_folder() -> None:
    """The demo project builds its middle models as ephemeral. revenue_daily
    takes the end folder default where it is proposed, so it takes the
    middle folder default where the answer moves it."""
    pristine = convert(NIGHTLY, project=THREE)
    question = _layer(pristine, "revenue_daily")
    (intermediate,) = [o for o in question.options if o.folder == "models/intermediate"]
    (mart,) = [o for o in question.options if o.folder == "models/marts"]
    assert "materialized as ephemeral" in intermediate.effect, intermediate.effect
    assert "materialized as table" in mart.effect, mart.effect

    moved = convert(
        NIGHTLY,
        project=THREE,
        answers={question.key: answer_for(question, "folder:models/intermediate")},
    )
    daily = _model(moved, "revenue_daily")
    assert daily.layer == "intermediate"
    assert daily.materialization is None, "the config is omitted, so the layer default applies"
    omitted = [d for d in moved.decisions if d.key == "assemble.materialization.revenue_daily"]
    assert omitted and "'ephemeral'" in omitted[0].action, omitted


def test_an_incremental_model_keeps_its_own_materialization_in_the_option() -> None:
    change = convert(NIGHTLY, project=THREE)

    for option in _layer(change, "revenue_events").options:
        assert "materialized as incremental" in option.effect, option.effect


# --- 6. the unique key reads as the config writes it


@pytest.mark.parametrize(
    ("columns", "spelled"),
    [
        (("order_id",), "unique_key='order_id'"),
        (("order_id", "amount"), "unique_key=['order_id', 'amount']"),
    ],
)
def test_the_unique_key_in_the_decision_matches_the_config(
    columns: tuple[str, ...], spelled: str
) -> None:
    question = _incremental_question(convert(ONE_APPEND), "revenue_events")
    change = convert(ONE_APPEND, answers={question.key: answer_for(question, "merge", columns)})

    (model,) = change.models
    assert spelled in render_model(model)
    rewritten = next(d for d in change.decisions if d.key == question.key)
    assert spelled in rewritten.action, rewritten.action


def test_the_unique_key_under_a_build_choice_matches_the_config_spelling() -> None:
    question = _incremental_question(convert(ONE_APPEND), "revenue_events")
    change = convert(
        ONE_APPEND,
        answers={question.key: answer_for(question, "merge", ("order_id",))},
        materializations={"revenue_events": "table"},
    )

    rewritten = next(d for d in change.decisions if d.key == question.key)
    assert "unique_key='order_id'" in rewritten.action, rewritten.action


# --- 7. and 8. the rewrite record counts and tells the truth


def test_one_reference_is_singular() -> None:
    change = convert(CHAIN, project=THREE)

    (rewrite,) = [d for d in change.decisions if d.key == "assemble.rewrite.revenue_daily"]
    assert "1 reference rewritten to ref()" in rewrite.action, rewrite.action
    assert "reference(s)" not in rewrite.action


def test_two_references_are_plural() -> None:
    change = convert(JOINED_ALONE, project=THREE)

    (rewrite,) = [d for d in change.decisions if d.key.startswith("assemble.rewrite.")]
    assert "2 references rewritten to source()" in rewrite.action, rewrite.action


def test_a_model_with_no_reference_is_not_said_to_run_as_jinja() -> None:
    change = convert("CREATE TABLE constants AS SELECT 1 AS one;\n", project=THREE)

    (rewrite,) = [d for d in change.decisions if d.key.startswith("assemble.rewrite.")]
    assert "reads no table" in rewrite.action, rewrite.action
    assert "Jinja" not in rewrite.reason, rewrite.reason
    assert rewrite.chosen


def test_a_model_whose_references_all_stay_as_written_is_not_said_to_be_rewritten() -> None:
    change = convert("CREATE TABLE copy_of AS SELECT id FROM legacy_table;\n", project=THREE)

    (rewrite,) = [d for d in change.decisions if d.key.startswith("assemble.rewrite.")]
    assert not rewrite.action.startswith("rewrote"), rewrite.action
    assert "no references needed rewriting" not in rewrite.action
    assert "runs as dbt Jinja" not in rewrite.reason, rewrite.reason
    assert [d for d in change.decisions if d.key.startswith("assemble.rewrite_unresolved.")]


def test_a_model_with_some_references_left_says_how_many() -> None:
    sql = (
        "CREATE TABLE mixed AS SELECT o.id FROM raw.orders AS o "
        "JOIN legacy_table AS l ON l.id = o.id;\n"
    )
    change = convert(sql, project=THREE)

    (rewrite,) = [d for d in change.decisions if d.key.startswith("assemble.rewrite.")]
    assert "1 reference rewritten to source()" in rewrite.action, rewrite.action
    assert "1 reference left as written" in rewrite.action, rewrite.action
    assert "1 of 2" in rewrite.reason, rewrite.reason


def test_the_unqualified_table_record_does_not_promise_a_later_resolution() -> None:
    change = convert("CREATE TABLE copy_of AS SELECT id FROM legacy_table;\n", project=THREE)

    (record,) = [d for d in change.decisions if d.key == "assemble.source_unqualified.legacy_table"]
    assert "Tier 2" not in record.reason, record.reason
    assert "until" not in record.reason, record.reason


# --- 9. the cross-project question


def test_the_cross_project_options_are_full_true_sentences() -> None:
    elsewhere = (context_for("core_platform"),)
    change = convert(NIGHTLY, project=THREE, elsewhere=elsewhere)

    (question,) = [d for d in change.decisions if d.key == "assemble.cross_ref.dim_customers"]
    for option in question.options:
        for text in (option.effect, option.plain):
            assert text[0].isupper() or text.startswith("dbt"), text
            assert text.endswith("."), text
    (source,) = [o for o in question.options if o.kind == "source"]
    assert "declares dim_customers in its sources.yml" not in source.effect, source.effect

    taken = convert(
        NIGHTLY,
        project=THREE,
        elsewhere=elsewhere,
        answers={question.key: answer_for(question, "cross_ref")},
    )
    (answered,) = [d for d in taken.decisions if d.key == "assemble.cross_ref.dim_customers"]
    assert answered.action.count("dim_customers") == 1, answered.action


# --- 10. grants after "Built as: ephemeral"


def test_the_grants_record_says_an_ephemeral_model_applies_none() -> None:
    change = convert(CHAIN, project=THREE, materializations={"revenue_daily": "ephemeral"})

    (grants,) = [d for d in change.decisions if d.key.startswith("tier1.grants.")]
    assert "dbt applies the grants after each build" not in grants.reason, grants.reason
    assert "ephemeral" in grants.reason, grants.reason
    assert "ephemeral" in grants.action, grants.action


def test_the_grants_record_is_unchanged_for_a_table() -> None:
    change = convert(CHAIN, project=THREE)

    (grants,) = [d for d in change.decisions if d.key.startswith("tier1.grants.")]
    assert "dbt applies the grants after each build" in grants.reason


# --- 11. refusals a reader can cause carry no internal key


def test_the_unknown_column_refusal_names_the_option_and_the_table_not_the_key() -> None:
    question = _incremental_question(convert(ONE_APPEND), "revenue_events")
    with pytest.raises(UnknownAnswerError) as refused:
        convert(ONE_APPEND, answers={question.key: Answer(merge_option().label, ("nope",))})

    message = str(refused.value)
    assert question.key not in message
    assert not message.startswith("tier2.")
    assert repr(merge_option().label) in message
    assert "revenue_events" in message
    assert "order_id, amount" in message, "what is allowed"
    assert "press it again" in message, "what to do"


def test_the_two_column_checked_refusal_names_the_option_and_the_table_not_the_key() -> None:
    question = _incremental_question(convert(ONE_APPEND), "revenue_events")
    with pytest.raises(UnknownAnswerError) as refused:
        convert(
            ONE_APPEND,
            answers={question.key: Answer(verify_option().label, ("order_id", "amount"))},
        )

    message = str(refused.value)
    assert question.key not in message
    assert repr(verify_option().label) in message
    assert "revenue_events" in message
    assert "can name only one column" in message
    assert "press it again" in message


# --- 12. layer options read as sentences on their own


def test_layer_option_texts_are_sentences() -> None:
    change = convert(NIGHTLY, project=THREE)

    for name in ("revenue_events", "revenue_daily"):
        for option in _layer(change, name).options:
            for text in (option.effect, option.plain):
                assert text[0].isupper(), text
                assert text.endswith("."), text


# --- review of #58: cross-project wording, the read count, the fallback

ONLY_CROSS = "INSERT INTO revenue_events SELECT c.name FROM analytics.dim_customers AS c;\n"


def _answered_cross(sql: str):  # type: ignore[no-untyped-def]
    elsewhere = (context_for("core_platform"),)
    pristine = convert(sql, project=THREE, elsewhere=elsewhere)
    (question,) = [d for d in pristine.decisions if d.key == "assemble.cross_ref.dim_customers"]
    return convert(
        sql,
        project=THREE,
        elsewhere=elsewhere,
        answers={question.key: answer_for(question, "cross_ref")},
    )


def test_a_rewrite_to_another_project_only_does_not_claim_this_project() -> None:
    change = _answered_cross(ONLY_CROSS)

    (rewrite,) = [d for d in change.decisions if d.key.startswith("assemble.rewrite.")]
    assert "of this project" not in rewrite.reason, rewrite.reason
    assert "a model of another project" in rewrite.reason, rewrite.reason


def test_a_rewrite_to_both_projects_names_both() -> None:
    change = _answered_cross(NIGHTLY)

    (rewrite,) = [d for d in change.decisions if d.key == "assemble.rewrite.revenue_events"]
    assert "a model or a source of this project" in rewrite.reason, rewrite.reason
    assert "a model of another project" in rewrite.reason, rewrite.reason


def test_a_self_join_of_one_raw_table_is_not_placed_in_staging() -> None:
    """A staging model uses no join, as the glossary says. Two reads of one
    table are a join, so the rule counts reads, not only distinct tables."""
    sql = (
        "CREATE TABLE order_pairs AS SELECT a.id, b.id AS parent_id FROM raw.orders AS a "
        "JOIN raw.orders AS b ON b.id = a.parent_id;\n"
    )
    change = convert(sql, project=THREE)

    assert _model(change, "order_pairs").layer != "staging"
    question = _layer(change, "order_pairs")
    assert "reads one table from outside this conversion 2 times" in question.plain_reason, (
        question.plain_reason
    )


def test_a_union_of_two_raw_tables_is_worded_as_combining_not_joining() -> None:
    sql = "CREATE TABLE all_orders AS SELECT id FROM raw.web UNION ALL SELECT id FROM raw.shop;\n"
    change = convert(sql, project=THREE)

    question = _layer(change, "all_orders")
    assert "join" not in question.reason.lower(), question.reason
    assert "combines" in question.reason, question.reason
    assert "all_orders combines 2 tables" in question.plain_reason, question.plain_reason


GRAPH = "this conversion reads its own dependency graph"
COMBINES = (
    "revenue_events reads 2 tables that this conversion does not build, and no model of this "
    "conversion. A clean-up model reads one raw table one time and combines nothing, so "
    "revenue_events is not a clean-up model"
)
NO_MIDDLE = (
    "The team has no folder for middle models, which read models and which models read. "
    "Common dbt practice keeps those models in a folder of their own"
)


@pytest.mark.parametrize(
    ("project", "sql", "name", "reason"),
    [
        (
            # jaffle_shop has an end folder (models/) and no middle folder.
            "jaffle_shop",
            NIGHTLY,
            "revenue_events",
            f"{GRAPH}. {COMBINES}. Other models of this conversion read revenue_events, so "
            f"revenue_events looks like a middle model. {NO_MIDDLE}. revenue_daily reads "
            "revenue_events. So this conversion follows the team and puts revenue_events in "
            "models/, the folder of revenue_daily",
        ),
        (
            # sources_at_root has only a clean-up folder: no end folder, no middle folder.
            "sources_at_root",
            JOINED_ALONE,
            "revenue_events",
            f"{GRAPH}. {COMBINES}. No model of this conversion reads revenue_events, so "
            "revenue_events looks like an end model. The team has no folder for end models, "
            "which no model reads, and no folder for middle models. So this conversion puts "
            "revenue_events at the model-path root, models/",
        ),
        (
            "sources_at_root",
            NIGHTLY,
            "revenue_daily",
            f"{GRAPH}. revenue_daily reads models of this conversion, and no model of this "
            "conversion reads revenue_daily. So revenue_daily looks like an end model. A middle "
            "model looks the same until the model that reads it exists. The team has no folder "
            "for end models, which no model reads, and no folder for middle models. So this "
            "conversion puts revenue_daily at the model-path root, models/",
        ),
    ],
)
def test_a_placement_that_falls_back_says_one_true_thing(
    project: str, sql: str, name: str, reason: str
) -> None:
    """With no folder of the model's own kind, the record must not first say
    that this conversion proposes a folder of that kind. It says what kind of
    model the rule found, then where the model goes and why."""
    change = convert(sql, project=project)

    (record,) = [d for d in change.decisions if d.key == f"assemble.placement.{name}"]
    assert record.tier == 2
    assert record.reason == reason


def test_a_folder_question_with_no_folder_of_the_proposed_kind_says_one_true_thing() -> None:
    """Two end folders and no middle folder: the middle model goes to the
    folder of the end model that reads it, and the reader is asked. The
    question's reason must not say that a middle folder is proposed."""
    base = context_for("guide_shop")
    finance = LayerInfo(name="finance", path="models/finance", prefix=None, materialization=None)
    ctx = dataclasses.replace(
        base,
        layers=(*base.layers, finance),
        folder_kinds=tuple(sorted((*base.folder_kinds, ("models/finance", "end")))),
    )
    change = convert(NIGHTLY, project="guide_shop", context=ctx)

    question = _layer(change, "revenue_events")
    assert [o.folder for o in question.options] == ["models/finance", "models/marts/marketing"]
    assert question.reason == (
        f"{GRAPH}. {COMBINES}. Other models of this conversion read revenue_events, so "
        f"revenue_events looks like a middle model. {NO_MIDDLE}. revenue_daily reads "
        "revenue_events. So this conversion follows the team and puts revenue_events in "
        "models/finance/, the folder of revenue_daily"
    )


def test_a_join_model_with_no_end_folder_says_why_to_the_reader() -> None:
    """sources_at_root has only a clean-up folder. A model that combines two
    tables is not a clean-up model, so it goes to the model-path root. The
    reader sees that in the plain register too."""
    change = convert(JOINED_ALONE, project="sources_at_root")

    assert _model(change, "revenue_events").path == "models/revenue_events.sql"
    (record,) = [d for d in change.decisions if d.key == "assemble.placement.revenue_events"]
    assert "revenue_events combines 2 tables" in record.plain_reason, record.plain_reason
    assert "no folder" in record.plain_reason, record.plain_reason


def test_the_fallback_of_a_middle_model_with_no_middle_folder_is_a_caution() -> None:
    """The middle model of a chain is a middle model by what reads it. With no
    middle folder the team differs from common dbt practice, so the record is
    a tier-2 caution with a plain reason (spec 6.6.6)."""
    chain = (
        "INSERT INTO a_events SELECT id FROM raw_orders;\n"
        "CREATE TABLE b_events AS SELECT id FROM a_events;\n"
        "CREATE TABLE c_events AS SELECT id FROM b_events;\n"
    )
    change = convert(chain, project="sources_at_root")

    (middle,) = [d for d in change.decisions if d.key == "assemble.placement.b_events"]
    assert middle.tier == 2
    assert "Common dbt practice keeps those models in a folder of their own" in middle.reason
    assert middle.plain_reason.startswith("Your project has no folder for models in the middle")


# --- 5. a read that two declared sources cover is reported, and the tool does not choose


def test_a_read_that_two_declared_sources_cover_says_only_what_is_true() -> None:
    ctx = context_for("jaffle_shop")  # source jaffle_shop reads main.raw_orders
    first = next(s for s in ctx.existing_sources if s.table == "raw_orders")
    ctx = dataclasses.replace(
        ctx,
        existing_sources=(*ctx.existing_sources, dataclasses.replace(first, source_name="twin")),
    )

    change = convert("SELECT a FROM main.raw_orders", project="jaffle_shop", context=ctx)

    (decision,) = [
        d for d in change.decisions if d.key == "assemble.source_ambiguous.main.raw_orders"
    ]
    assert decision.tier == 2
    assert decision.reason == (
        "These declared sources read this schema and table: "
        "jaffle_shop.raw_orders (models/staging/_sources.yml), "
        "twin.raw_orders (models/staging/_sources.yml). So this conversion cannot choose one "
        "of them. The reference stays as written"
    )
    assert decision.plain_reason == (
        "These sources of your project all read raw_orders in the schema main: "
        "jaffle_shop.raw_orders (models/staging/_sources.yml), "
        "twin.raw_orders (models/staging/_sources.yml). The script does not say which one it "
        "means. So this tool did not pick one. The reference stays as written."
    )
    assert "database" not in decision.reason + decision.plain_reason
    assert change.sources == ()


def test_a_declared_relation_says_in_both_registers_that_nothing_is_declared_twice() -> None:
    change = convert("SELECT a FROM main.raw_orders", project="jaffle_shop")

    (decision,) = [d for d in change.decisions if d.key == "assemble.source_dedup.main.raw_orders"]
    assert decision.plain_reason == (
        "Your project already declares jaffle_shop.raw_orders in models/staging/_sources.yml. "
        "So this tool did not declare it a second time."
    )
