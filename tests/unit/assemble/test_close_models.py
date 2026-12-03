"""The close-model check (spec 6.8.3): team models that compute the same aggregate."""

import dataclasses

from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble.close import CloseModel, close_models, unchecked_team_models
from dbtw.core.context import ModelInfo, ProjectContext

SCRIPT = (
    "CREATE TABLE order_totals AS SELECT o.customer_id, SUM(o.amount) AS total "
    "FROM raw.orders o GROUP BY 1;"
)


def _team(name: str, code: str) -> ModelInfo:
    return ModelInfo(
        name=name,
        path=f"models/marts/{name}.sql",
        layer="models/marts",
        reads_sources=(),
        reads_models=(),
        raw_code=code,
        columns=(),
    )


def _ctx(*team: ModelInfo) -> ProjectContext:
    return dataclasses.replace(context_for(), existing_models=team)


def test_a_team_model_with_the_same_sum_over_the_same_source_column_is_close():
    team = _team(
        "revenue",
        "select sum(amount) as revenue from {{ source('raw', 'orders') }}",
    )
    ctx = _ctx(team)
    found = close_models(convert(SCRIPT, context=ctx), ctx)
    assert found == (CloseModel("stg_order_totals", "revenue", "sum(amount) from raw.orders"),)


def test_a_different_aggregate_of_the_same_column_is_not_close():
    ctx = _ctx(_team("t", "select avg(amount) from {{ source('raw', 'orders') }}"))
    assert close_models(convert(SCRIPT, context=ctx), ctx) == ()


def test_the_same_aggregate_of_a_column_of_another_table_is_not_close():
    ctx = _ctx(_team("t", "select sum(amount) from {{ source('raw', 'refunds') }}"))
    assert close_models(convert(SCRIPT, context=ctx), ctx) == ()


def test_an_alias_is_followed_to_its_table_in_a_join():
    code = (
        "select sum(o.amount) from {{ ref('stg_customers') }} c "
        "join {{ source('raw', 'orders') }} o on o.customer_id = c.customer_id"
    )
    ctx = _ctx(_team("joined", code))
    (found,) = close_models(convert(SCRIPT, context=ctx), ctx)
    assert (found.team_model, found.measure) == ("joined", "sum(amount) from raw.orders")


def test_a_cte_is_followed_one_level():
    code = "with o as (select amount from {{ source('raw', 'orders') }}) select sum(amount) from o"
    ctx = _ctx(_team("via_cte", code))
    (found,) = close_models(convert(SCRIPT, context=ctx), ctx)
    assert found.measure == "sum(amount) from raw.orders"


def test_a_column_that_two_tables_could_own_is_not_guessed():
    code = (
        "select sum(amount) from {{ source('raw', 'orders') }} a "
        "join {{ source('raw', 'refunds') }} b on a.id = b.id"
    )
    ctx = _ctx(_team("ambiguous", code))
    assert close_models(convert(SCRIPT, context=ctx), ctx) == ()


def test_a_team_model_with_other_jinja_is_skipped_and_counted():
    plain = _team("plain", "select 1 as a")
    macro = _team(
        "macro",
        "select sum(amount) from {{ source('raw', 'orders') }} where d > {{ var('d') }}",
    )
    block = _team(
        "block",
        "{% if true %}select sum(amount) from {{ source('raw', 'orders') }}{% endif %}",
    )
    ctx = _ctx(plain, macro, block)
    assert close_models(convert(SCRIPT, context=ctx), ctx) == ()
    assert unchecked_team_models(ctx, None) == ("block", "macro")


def test_none_found_when_the_team_has_no_models():
    ctx = _ctx()
    assert close_models(convert(SCRIPT, context=ctx), ctx) == ()
    assert unchecked_team_models(ctx, None) == ()


def test_count_distinct_is_not_the_same_as_count():
    script = "CREATE TABLE t AS SELECT COUNT(DISTINCT customer_id) AS n FROM raw.orders;"
    plain = _team("plain_count", "select count(customer_id) from {{ source('raw', 'orders') }}")
    distinct = _team(
        "distinct_count", "select count(distinct customer_id) from {{ source('raw', 'orders') }}"
    )
    ctx = _ctx(plain, distinct)
    (found,) = close_models(convert(script, context=ctx), ctx)
    assert found == CloseModel(
        "stg_t", "distinct_count", "count(distinct customer_id) from raw.orders"
    )


def test_results_are_in_model_order_then_team_model_name():
    a = _team("b_team", "select sum(amount) from {{ source('raw', 'orders') }}")
    b = _team("a_team", "select sum(amount) from {{ source('raw', 'orders') }}")
    ctx = _ctx(a, b)
    found = close_models(convert(SCRIPT, context=ctx), ctx)
    assert [f.team_model for f in found] == ["a_team", "b_team"]


def test_a_team_model_whose_sql_does_not_parse_is_skipped_and_named():
    broken = _team("broken", "select sum(amount from {{ source('raw', 'orders') }}")
    plain = _team("plain", "select 1 as a")
    ctx = _ctx(broken, plain)
    change = convert(SCRIPT, context=ctx)
    assert close_models(change, ctx) == ()
    assert unchecked_team_models(ctx, change.dialect) == ("broken",)


def test_team_code_is_read_in_the_dialect_of_the_script():
    # `TOP` parses in T-SQL and not in the default dialect.
    team = _team(
        "top_revenue",
        "select top 5 sum(amount) as revenue from {{ source('raw', 'orders') }}",
    )
    ctx = _ctx(team)
    assert unchecked_team_models(ctx, "tsql") == ()
    assert unchecked_team_models(ctx, None) == ("top_revenue",)
    script = "CREATE TABLE order_totals AS SELECT SUM(amount) AS total FROM raw.orders;"
    (found,) = close_models(convert(script, dialect="tsql", context=ctx), ctx)
    assert found.team_model == "top_revenue"
