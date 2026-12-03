"""The steps of a model, and how one step is lifted into a model of its own.

A step is a part of the person's SQL that reads one raw table and nothing
else: a CTE whose whole body reads exactly one table that this project does
not build, or a direct read of such a table in the main SELECT. A step is
what a clean copy (a staging model) can replace. Everything else stays in
the model: a CTE that combines two tables, a CTE that reads another CTE, a
read of a system table, and a read of a model that the project already has.
"""

from __future__ import annotations

import sqlglot
from tests.unit.assemble.helpers import context_for

from dbtw.core.assemble.steps import Step, lift, steps_of
from dbtw.core.assemble.types import TableRef
from dbtw.core.passes import ModelDraft


def _draft(body: str, name: str = "m") -> ModelDraft:
    return ModelDraft(
        name=name,
        qualified_name=name,
        identity=("", "", name),
        body=sqlglot.parse_one(body).sql(pretty=True),
        materialization="table",
        grants=(),
        source_indices=(0,),
        leading_comments=(),
    )


def _steps(body: str, project: str = "guide_shop") -> tuple[Step, ...]:
    return steps_of(_draft(body), context_for(project), None)


def _summary(steps: tuple[Step, ...]) -> list[tuple[str, str, str, tuple[str, ...]]]:
    return [(s.kind, s.name, f"{s.reads.db}.{s.reads.name}", s.columns) for s in steps]


TWO_CTES = (
    "WITH o AS (SELECT id, amount FROM shop.orders WHERE amount > 0), "
    "p AS (SELECT order_id, paid FROM shop.payments) "
    "SELECT o.id, p.paid FROM o JOIN p ON p.order_id = o.id"
)


def test_a_cte_that_reads_one_raw_table_is_a_step_in_body_order() -> None:
    steps = _steps(TWO_CTES)

    assert _summary(steps) == [("cte", "o", "shop.orders", ()), ("cte", "p", "shop.payments", ())]
    assert all(s.model == "m" for s in steps)
    assert steps[1].body is not None
    assert steps[1].body.sql() == "SELECT order_id, paid FROM shop.payments"


def test_a_cte_that_reads_two_tables_is_not_a_step() -> None:
    steps = _steps(
        "WITH both_ AS (SELECT o.id, c.name FROM shop.orders AS o "
        "JOIN shop.customers AS c ON c.id = o.cid), "
        "p AS (SELECT order_id FROM shop.payments) "
        "SELECT * FROM both_ JOIN p ON p.order_id = both_.id"
    )

    assert _summary(steps) == [("cte", "p", "shop.payments", ())]


def test_a_cte_that_reads_a_second_table_in_a_subquery_is_not_a_step() -> None:
    steps = _steps(
        "WITH o AS (SELECT id FROM shop.orders WHERE cid IN (SELECT id FROM shop.customers)), "
        "p AS (SELECT order_id FROM shop.payments) "
        "SELECT * FROM o JOIN p ON p.order_id = o.id"
    )

    assert _summary(steps) == [("cte", "p", "shop.payments", ())]


def test_a_cte_that_reads_another_cte_is_not_a_step() -> None:
    steps = _steps(
        "WITH o AS (SELECT id FROM shop.orders), "
        "big AS (SELECT id FROM o WHERE id > 10) "
        "SELECT * FROM big JOIN shop.payments AS p ON p.order_id = big.id"
    )

    assert [(s.kind, s.name) for s in steps] == [("cte", "o"), ("direct", "p")]


def test_a_direct_read_in_the_main_select_is_a_step_with_the_columns_it_uses() -> None:
    steps = _steps(
        "SELECT o.id, r.region_name FROM raw.orders AS o "
        "JOIN raw.regions r ON r.code = o.region_code WHERE r.zone > 1"
    )

    assert _summary(steps) == [
        ("direct", "o", "raw.orders", ("id", "region_code")),
        ("direct", "r", "raw.regions", ("region_name", "code", "zone")),
    ]
    assert all(s.body is None for s in steps)


def test_a_direct_read_whose_columns_cannot_all_be_named_selects_every_column() -> None:
    star = _steps("SELECT o.id, x.* FROM raw.orders AS o JOIN raw.extra AS x ON x.id = o.id")
    bare = _steps("SELECT o.id, note FROM raw.orders AS o JOIN raw.extra AS x ON x.id = o.id")

    assert _summary(star) == [
        ("direct", "o", "raw.orders", ("id",)),
        ("direct", "x", "raw.extra", ()),
    ]
    # `note` has no table, and two tables could hold it.
    assert _summary(bare) == [
        ("direct", "o", "raw.orders", ()),
        ("direct", "x", "raw.extra", ()),
    ]


def test_a_system_table_or_a_project_model_is_not_a_step() -> None:
    system = _steps(
        "SELECT o.id, t.table_name FROM raw.orders AS o "
        "JOIN information_schema.tables AS t ON t.table_name = o.name"
    )
    model = _steps(
        "SELECT s.order_id, r.code FROM stg_orders AS s JOIN raw.regions AS r ON r.id = s.id",
        project="jaffle_shop",
    )

    assert _summary(system) == [("direct", "o", "raw.orders", ("id", "name"))]
    assert _summary(model) == [("direct", "r", "raw.regions", ("code", "id"))]


def test_a_direct_read_whose_columns_name_the_schema_is_not_a_step() -> None:
    steps = _steps(
        "SELECT raw.orders.id, r.code FROM raw.orders "
        "JOIN raw.regions AS r ON r.id = raw.orders.rid"
    )

    assert _summary(steps) == [("direct", "r", "raw.regions", ("code", "id"))]


def test_a_table_this_change_builds_is_not_a_step() -> None:
    draft = _draft("SELECT a.id, b.v FROM analytics.a AS a JOIN raw.b AS b ON b.id = a.id")

    steps = steps_of(draft, context_for("guide_shop"), None, built=frozenset({"analytics.a"}))

    assert [s.reads for s in steps] == [TableRef(catalog="", db="raw", name="b")]


def test_a_model_that_is_itself_a_clean_copy_has_no_steps() -> None:
    assert _steps("SELECT id, amount FROM raw.orders WHERE amount > 0") == ()
    assert _steps("WITH o AS (SELECT id FROM raw.orders) SELECT id FROM o") == ()


def test_lifting_a_cte_step_moves_its_select_and_keeps_the_name_as_an_alias() -> None:
    draft = _draft(TWO_CTES)
    step = steps_of(draft, context_for("guide_shop"), None)[1]

    new, parent = lift(draft, step, "stg_payments", dialect=None, materialization="view")

    assert (new.name, new.qualified_name, new.materialization) == (
        "stg_payments",
        "stg_payments",
        "view",
    )
    assert sqlglot.parse_one(new.body).sql() == "SELECT order_id, paid FROM shop.payments"
    assert new.source_indices == ()
    assert sqlglot.parse_one(parent.body).sql() == (
        "WITH o AS (SELECT id, amount FROM shop.orders WHERE amount > 0) "
        "SELECT o.id, p.paid FROM o JOIN stg_payments AS p ON p.order_id = o.id"
    )
    assert (parent.name, parent.source_indices) == ("m", (0,))


def test_lifting_the_last_cte_removes_the_with_clause() -> None:
    draft = _draft(
        "WITH p AS (SELECT order_id FROM shop.payments) "
        "SELECT pay.order_id, o.id FROM p AS pay JOIN raw.orders AS o ON o.id = pay.order_id"
    )
    step = steps_of(draft, context_for("guide_shop"), None)[0]

    _, parent = lift(draft, step, "stg_payments", dialect=None, materialization="view")

    assert sqlglot.parse_one(parent.body).sql() == (
        "SELECT pay.order_id, o.id FROM stg_payments AS pay JOIN raw.orders AS o "
        "ON o.id = pay.order_id"
    )


def test_lifting_a_direct_step_selects_the_used_columns_and_keeps_the_alias() -> None:
    draft = _draft(
        "SELECT o.id, regions.region_name FROM raw.orders AS o "
        "JOIN raw.regions ON regions.code = o.region_code"
    )
    regions = steps_of(draft, context_for("guide_shop"), None)[1]

    new, parent = lift(draft, regions, "stg_regions", dialect=None, materialization="view")

    assert regions.name == "regions"
    assert sqlglot.parse_one(new.body).sql() == "SELECT region_name, code FROM raw.regions"
    assert sqlglot.parse_one(parent.body).sql() == (
        "SELECT o.id, regions.region_name FROM raw.orders AS o "
        "JOIN stg_regions AS regions ON regions.code = o.region_code"
    )


def test_lifting_a_direct_step_with_unknown_columns_selects_star() -> None:
    draft = _draft("SELECT o.id, x.* FROM raw.orders AS o JOIN raw.extra AS x ON x.id = o.id")
    extra = steps_of(draft, context_for("guide_shop"), None)[1]

    new, parent = lift(draft, extra, "stg_extra", dialect=None, materialization="view")

    assert sqlglot.parse_one(new.body).sql() == "SELECT * FROM raw.extra"
    assert sqlglot.parse_one(parent.body).sql() == (
        "SELECT o.id, x.* FROM raw.orders AS o JOIN stg_extra AS x ON x.id = o.id"
    )
