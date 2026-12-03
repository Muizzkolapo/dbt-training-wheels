"""Does a team model already have the measure of a new model? (spec 6.8.3)

Each test converts a small script with the real pipeline against the
`guide_shop` fixture project, and edits team models into its context. The
fixture's own staging models (`stg_shop__orders`, `stg_shop__customers`) are
read from its committed project map.
"""

from __future__ import annotations

import dataclasses

from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.context import ModelInfo, ProjectContext
from dbtw.core.exists import ExistingMeasure, existing_measures

ORDERS = ("shop", "orders")
CUSTOMERS = ("shop", "customers")

REVENUE = (
    "CREATE TABLE revenue AS SELECT customer_id, SUM(amount) AS total FROM shop.orders GROUP BY 1;"
)


def _team(
    name: str,
    code: str,
    *,
    sources: tuple[tuple[str, str], ...] = (),
    models: tuple[str, ...] = (),
) -> ModelInfo:
    return ModelInfo(
        name=name,
        path=f"models/marts/marketing/{name}.sql",
        layer="models/marts",
        reads_sources=sources,
        reads_models=models,
        raw_code=code,
        columns=(),
    )


def _ctx(*team: ModelInfo) -> ProjectContext:
    """The guide_shop context with `team` added to its models."""
    base = context_for("guide_shop")
    return dataclasses.replace(base, existing_models=(*base.existing_models, *team))


def _found(script: str, ctx: ProjectContext) -> tuple[ExistingMeasure, ...]:
    return existing_measures(convert(script, project="guide_shop", context=ctx), ctx)


def test_same_sum_over_same_source_is_found():
    team = _team(
        "order_revenue",
        "select customer_id, sum(amount) as revenue\n"
        "from {{ source('shop', 'orders') }}\ngroup by 1",
        sources=(ORDERS,),
    )
    assert _found(REVENUE, _ctx(team)) == (
        ExistingMeasure(
            model="order_revenue",
            path="models/marts/marketing/order_revenue.sql",
            measure="sum(amount)",
        ),
    )


def test_found_through_one_staging_model():
    team = _team(
        "customer_revenue",
        "select o.customer_id, sum(o.amount) as revenue\n"
        "from {{ ref('stg_shop__orders') }} as o\ngroup by 1",
        models=("stg_shop__orders",),
    )
    (found,) = _found(REVENUE, _ctx(team))
    assert (found.model, found.measure) == ("customer_revenue", "sum(amount)")


def test_other_column_is_not_found():
    team = _team(
        "order_tax",
        "select sum(tax) as tax from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(REVENUE, _ctx(team)) == ()


def test_count_star_is_not_a_measure():
    script = "CREATE TABLE order_count AS SELECT COUNT(*) AS n FROM shop.orders;"
    team = _team(
        "orders_counted",
        "select count(*) as n from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(script, _ctx(team)) == ()


def test_unparseable_team_model_is_skipped():
    broken = _team(
        "a_broken",
        "select sum(amount from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    good = _team(
        "b_good",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    found = _found(REVENUE, _ctx(broken, good))
    assert [f.model for f in found] == ["b_good"]


def test_no_team_models_gives_empty():
    ctx = dataclasses.replace(context_for("guide_shop"), existing_models=())
    assert _found(REVENUE, ctx) == ()


def test_same_column_of_another_source_table_is_not_found():
    team = _team(
        "customer_amounts",
        "select sum(amount) as total from {{ source('shop', 'customers') }}",
        sources=(CUSTOMERS,),
    )
    assert _found(REVENUE, _ctx(team)) == ()


def test_same_column_through_a_staging_model_of_another_source_is_not_found():
    staging = _team(
        "stg_customer_amounts",
        "select id as customer_id, amount from {{ source('shop', 'customers') }}",
        sources=(CUSTOMERS,),
    )
    team = _team(
        "customer_amounts",
        "select sum(c.amount) as total from {{ ref('stg_customer_amounts') }} as c",
        models=("stg_customer_amounts",),
    )
    assert _found(REVENUE, _ctx(staging, team)) == ()


def test_other_aggregate_of_the_same_column_is_not_found():
    team = _team(
        "average_order",
        "select avg(amount) as average from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(REVENUE, _ctx(team)) == ()


def test_count_distinct_is_not_the_same_as_count():
    script = "CREATE TABLE buyers AS SELECT COUNT(DISTINCT customer_id) AS n FROM shop.orders;"
    plain = _team(
        "a_plain_count",
        "select count(customer_id) as n from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    distinct = _team(
        "b_distinct_count",
        "select count(distinct customer_id) as n from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    found = _found(script, _ctx(plain, distinct))
    assert [(f.model, f.measure) for f in found] == [
        ("b_distinct_count", "count(distinct customer_id)")
    ]


def test_column_names_compare_case_insensitively():
    team = _team(
        "loud_revenue",
        "select SUM(AMOUNT) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    (found,) = _found(REVENUE, _ctx(team))
    assert found.measure == "sum(amount)"


def test_new_measure_read_through_a_cte_is_traced_to_its_source():
    script = (
        "CREATE TABLE revenue AS WITH paid AS "
        "(SELECT customer_id, amount AS paid_amount FROM shop.orders WHERE amount > 0) "
        "SELECT customer_id, SUM(paid_amount) AS total FROM paid GROUP BY 1;"
    )
    team = _team(
        "order_revenue",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    (found,) = _found(script, _ctx(team))
    assert (found.model, found.measure) == ("order_revenue", "sum(amount)")


def test_new_measure_read_through_a_model_step_is_traced_to_its_source():
    script = (
        "CREATE TABLE paid AS SELECT customer_id, amount FROM shop.orders WHERE amount > 0;\n"
        "CREATE TABLE revenue AS SELECT customer_id, SUM(amount) AS total FROM paid GROUP BY 1;"
    )
    change = convert(script, project="guide_shop", context=_ctx())
    # The second model reads the first as a model of this change, not as a source.
    (reader,) = [m for m in change.models if "SUM(amount)" in m.body]
    assert "{{ ref(" in reader.body
    team = _team(
        "order_revenue",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    (found,) = _found(script, _ctx(team))
    assert found.model == "order_revenue"


def test_new_measure_read_from_a_team_model_is_not_traced():
    script = "CREATE TABLE revenue AS SELECT SUM(amount) AS total FROM stg_shop__orders;"
    change = convert(script, project="guide_shop", context=_ctx())
    # The engine reads the table as the team model, which the change does not carry.
    assert "{{ ref('stg_shop__orders') }}" in change.models[0].body
    team = _team(
        "order_revenue",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(script, _ctx(team)) == ()


def test_new_measure_over_a_computed_column_is_not_traced():
    script = (
        "CREATE TABLE revenue AS WITH doubled AS "
        "(SELECT customer_id, amount * 2 AS amount FROM shop.orders) "
        "SELECT customer_id, SUM(amount) AS total FROM doubled GROUP BY 1;"
    )
    team = _team(
        "order_revenue",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(script, _ctx(team)) == ()


def test_new_column_that_two_tables_could_own_is_not_guessed():
    script = (
        "CREATE TABLE revenue AS SELECT o.customer_id, SUM(amount) AS total "
        "FROM shop.orders o JOIN shop.customers c ON o.customer_id = c.id GROUP BY 1;"
    )
    team = _team(
        "order_revenue",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(script, _ctx(team)) == ()


def test_team_column_renamed_in_its_staging_model_is_not_the_same_column():
    staging = _team(
        "stg_priced",
        "select id as order_id, price as amount from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    team = _team(
        "priced_revenue",
        "select sum(amount) as revenue from {{ ref('stg_priced') }}",
        models=("stg_priced",),
    )
    assert _found(REVENUE, _ctx(staging, team)) == ()


def test_team_measure_two_models_away_is_not_found():
    middle = _team(
        "int_orders",
        "select * from {{ ref('stg_shop__orders') }}",
        models=("stg_shop__orders",),
    )
    team = _team(
        "far_revenue",
        "select sum(amount) as revenue from {{ ref('int_orders') }}",
        models=("int_orders",),
    )
    assert _found(REVENUE, _ctx(middle, team)) == ()


def test_window_sum_is_not_a_measure():
    team = _team(
        "running_revenue",
        "select sum(amount) over (order by ordered_at) as running "
        "from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    assert _found(REVENUE, _ctx(team)) == ()


def test_team_config_call_is_read_and_other_jinja_is_skipped():
    configured = _team(
        "a_configured",
        "{{ config(materialized='table', tags=['finance']) }}\n"
        "select sum(amount) as revenue from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    macro = _team(
        "b_macro",
        "select sum(amount) as revenue from {{ source('shop', 'orders') }} "
        "where ordered_at > {{ var('start') }}",
        sources=(ORDERS,),
    )
    found = _found(REVENUE, _ctx(configured, macro))
    assert [f.model for f in found] == ["a_configured"]


def test_one_row_for_each_team_model_in_name_order_with_its_first_measure():
    script = (
        "CREATE TABLE revenue AS SELECT customer_id, SUM(amount) AS total, "
        "MAX(amount) AS largest FROM shop.orders GROUP BY 1;"
    )
    both = _team(
        "b_both",
        "select sum(amount) as s, max(amount) as m from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    one = _team(
        "a_one",
        "select sum(amount) as s from {{ source('shop', 'orders') }}",
        sources=(ORDERS,),
    )
    found = _found(script, _ctx(both, one))
    assert [(f.model, f.measure) for f in found] == [
        ("a_one", "sum(amount)"),
        ("b_both", "max(amount)"),
    ]


def _found_in(dialect: str, team_code: str) -> tuple[ExistingMeasure, ...]:
    """The measures of REVENUE, read as `dialect`, that the team model `team_code` has."""
    ctx = _ctx(_team("order_revenue", team_code, sources=(ORDERS,)))
    return existing_measures(
        convert(REVENUE, project="guide_shop", dialect=dialect, context=ctx), ctx
    )


def test_filtered_aggregate_is_not_a_measure():
    code = (
        "select sum(amount) filter (where amount > 0) as paid from {{ source('shop', 'orders') }}"
    )
    assert _found_in("postgres", code) == ()


def test_window_under_ignore_nulls_is_not_a_measure():
    code = "select sum(amount ignore nulls) over () as running from {{ source('shop', 'orders') }}"
    assert _found_in("bigquery", code) == ()


def test_ignore_nulls_keeps_the_measure():
    # SUM skips NULLs already: IGNORE NULLS removes no row from the measure.
    code = "select sum(amount ignore nulls) as revenue from {{ source('shop', 'orders') }}"
    (found,) = _found_in("bigquery", code)
    assert found.measure == "sum(amount)"


def test_column_replaced_by_a_star_is_not_traced():
    code = (
        "with c as (select * replace (amount * 100 as amount) from {{ source('shop', 'orders') }}) "
        "select sum(amount) as revenue from c"
    )
    assert _found_in("bigquery", code) == ()


def test_column_renamed_by_a_star_traces_to_its_old_name():
    code = (
        "with c as (select * rename (amount as paid) from {{ source('shop', 'orders') }}) "
        "select sum(paid) as revenue from c"
    )
    (found,) = _found_in("snowflake", code)
    assert (found.model, found.measure) == ("order_revenue", "sum(amount)")


def test_old_name_of_a_renamed_column_is_not_traced():
    code = (
        "with c as (select * rename (amount as paid) from {{ source('shop', 'orders') }}) "
        "select sum(amount) as revenue from c"
    )
    assert _found_in("snowflake", code) == ()


def test_column_excluded_from_a_star_is_not_traced():
    code = (
        "with c as (select * exclude (amount) from {{ source('shop', 'orders') }}) "
        "select sum(amount) as revenue from c"
    )
    assert _found_in("snowflake", code) == ()


def test_cte_name_resolves_in_its_own_scope():
    # The inner `c` is a different table, and the outer SELECT reads the outer `c`.
    code = (
        "with c as (select amount from {{ source('shop', 'orders') }}) "
        "select sum(amount) as revenue, "
        "(with c as (select 1 as amount) select max(amount) from c) as top "
        "from c"
    )
    (found,) = _found_in("duckdb", code)
    assert found.measure == "sum(amount)"
