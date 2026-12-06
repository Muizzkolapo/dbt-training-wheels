"""A script that reads a table of a team model or seed reads it with ref() (issues #66, #67).

Persona test on dbt-labs/jaffle_shop. A person who is new to dbt copied SQL
from the warehouse:

- `main.raw_orders` (a seed of the team) became a raw table: a sources.yml
  entry and a clean-copy card with the seed's own name. The first write then
  refused the name, and the guide told the person to change the table name
  in the SQL. The name was correct.
- `main.customers` (a model of the team) became `source('main', 'customers')`.
"""

from __future__ import annotations

import dataclasses

import pytest
from tests.contexts import committed_context
from tests.unit.assemble.helpers import convert

from dbtw.core.assemble.team import team_node, team_tables
from dbtw.core.assemble.types import TableRef
from dbtw.core.context import ProjectContext
from dbtw.core.context.types import TeamRelation

# The committed jaffle_shop map: each model writes memory.main.<name>.
SEEDS = ("raw_customers", "raw_orders")


def _with_seeds() -> ProjectContext:
    """The committed jaffle_shop map, with the seeds of dbt-labs/jaffle_shop.

    The committed map declares a source on raw_orders and raw_customers. The
    real project has seeds of those names and no source on them, so the
    sources go: a seed with a source of the team is read with that source
    (`test_a_seed_that_the_team_reads_with_source_is_read_with_that_source`).
    """
    ctx = committed_context("jaffle_shop")
    seeds = tuple(TeamRelation("memory", "main", name, "seed", name) for name in SEEDS)
    sources = tuple(s for s in ctx.existing_sources if s.identifier not in SEEDS)
    return dataclasses.replace(
        ctx,
        existing_seeds=SEEDS,
        team_relations=(*ctx.team_relations, *seeds),
        existing_sources=sources,
    )


def _ref(catalog: str, db: str, name: str) -> TableRef:
    return TableRef(catalog=catalog, db=db, name=name)


def _model(change, name: str):
    return next(m for m in change.models if m.name == name)


def test_the_context_has_the_table_of_each_team_model():
    relations = committed_context("jaffle_shop").team_relations
    assert TeamRelation("memory", "main", "customers", "model", "customers") in relations
    assert {r.kind for r in relations} == {"model"}


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        (_ref("", "main", "customers"), "customers"),
        (_ref("", "MAIN", "Customers"), "customers"),
        (_ref("memory", "main", "customers"), "customers"),
        (_ref("", "", "raw_orders"), "raw_orders"),
        (_ref("", "main", "raw_orders"), "raw_orders"),
    ],
)
def test_a_table_of_the_team_names_its_node(ref, expected):
    found = team_node(ref, _with_seeds())
    assert found is not None and found.name == expected


@pytest.mark.parametrize(
    "ref",
    [
        _ref("", "raw", "customers"),  # another schema
        _ref("other_db", "main", "customers"),  # another database
        _ref("", "", "customers"),  # a bare model name: resolve.py matches it already
        _ref("mydb", "", "customers"),  # a catalog and no schema
        _ref("", "main", "nothing_here"),
    ],
)
def test_another_table_names_no_node(ref):
    assert team_node(ref, _with_seeds()) is None


def test_two_nodes_on_one_schema_and_table_name_none():
    ctx = committed_context("jaffle_shop")
    twin = TeamRelation("other_db", "main", "customers", "model", "customers_copy")
    ctx = dataclasses.replace(ctx, team_relations=(*ctx.team_relations, twin))
    assert team_node(_ref("", "main", "customers"), ctx) is None
    assert team_node(_ref("other_db", "main", "customers"), ctx) is not None


def test_team_tables_has_both_spellings():
    tables = team_tables(committed_context("jaffle_shop"))
    assert {"main.customers", "memory.main.customers"} <= tables


def test_a_qualified_read_of_a_team_model_is_its_ref():
    change = convert("SELECT customer_id, number_of_orders FROM main.customers")
    body = change.models[0].body
    assert "{{ ref('customers') }}" in body
    assert "source(" not in body
    assert change.sources == ()
    record = next(d for d in change.decisions if d.key.startswith("assemble.rewrite_team."))
    assert record.action.endswith("now reads {{ ref('customers') }}")
    assert "the table of the model customers of your team" in record.reason


def test_a_read_of_a_team_seed_is_its_ref_and_asks_no_clean_copy():
    sql = (
        "SELECT o.id, c.first_name FROM main.raw_orders o "
        "JOIN main.raw_customers c ON c.id = o.user_id"
    )
    change = convert(sql, context=_with_seeds())
    assert len(change.models) == 1
    body = change.models[0].body
    assert "{{ ref('raw_orders') }}" in body and "{{ ref('raw_customers') }}" in body
    assert change.sources == ()
    assert change.seeds == ()
    # A table of the team is not a raw table: no reuse card and no clean-copy card.
    asked = [d.key for d in change.decisions if d.question]
    assert not [k for k in asked if k.startswith(("assemble.reuse.", "assemble.clean_copy."))]


def test_a_bare_read_of_a_team_seed_is_its_ref():
    change = convert("SELECT id, status FROM raw_orders", context=_with_seeds())
    assert "{{ ref('raw_orders') }}" in change.models[0].body
    assert not [d for d in change.decisions if d.key.startswith("assemble.rewrite_unresolved.")]


def test_a_table_that_the_script_builds_is_not_the_team_model():
    """A draft that writes the same table comes first: the change builds it."""
    sql = (
        "CREATE TABLE main.customers AS SELECT 1 AS customer_id;\n"
        "SELECT customer_id FROM main.customers"
    )
    change = convert(sql)
    reader = next(m for m in change.models if "customer_id FROM" in m.body or "ref(" in m.body)
    assert not [d for d in change.decisions if d.key.startswith("assemble.rewrite_team.")]
    assert "source(" not in reader.body


def _with_seed_sources() -> ProjectContext:
    """jaffle-sl-template: each seed is declared as a source of the team too."""
    from dbtw.core.context.types import SourceInfo

    ctx = _with_seeds()
    declared = tuple(
        SourceInfo("ecom", name, "models/staging/__sources.yml", "dbt_dev", name) for name in SEEDS
    )
    return dataclasses.replace(ctx, existing_sources=(*ctx.existing_sources, *declared))


@pytest.mark.parametrize("read", ["main.raw_orders", "raw_orders"])
def test_a_seed_that_the_team_reads_with_source_is_read_with_that_source(read: str) -> None:
    """Issue #101 (jaffle-sl-template). The team declares a source on each of
    its seeds, and its rule says "a model reads it with source()". The new
    model read the seed with ref(), and so skipped the team's rule."""
    change = convert(
        f"CREATE TABLE totals AS SELECT customer_id, count(*) AS n FROM {read} GROUP BY 1",
        context=_with_seed_sources(),
    )
    body = _model(change, "totals").body
    assert "{{ source('ecom', 'raw_orders') }}" in body
    assert "ref('raw_orders')" not in body
    # No new source declaration of a table that the team declares already.
    assert not change.sources


# -- With no production map: a match by name (issue #101) -----------------------


def _no_production() -> ProjectContext:
    """jaffle_shop as the tool reads it with no saved production map: the
    team models write a development schema, and the script names production."""
    ctx = committed_context("jaffle_shop")
    relations = tuple(dataclasses.replace(r, schema="dbt_dana") for r in ctx.team_relations)
    return dataclasses.replace(ctx, team_relations=relations, production_known=False)


def test_with_no_production_map_a_read_matches_a_team_model_by_name():
    found = team_node(_ref("", "analytics", "customers"), _no_production())
    assert found is not None and found.name == "customers"


def test_with_a_production_map_a_read_in_another_schema_matches_nothing():
    ctx = dataclasses.replace(_no_production(), production_known=True)
    assert team_node(_ref("", "analytics", "customers"), ctx) is None


def test_a_declared_source_on_the_table_wins_over_the_match_by_name():
    ctx = _no_production()
    (source,) = [s for s in ctx.existing_sources if s.identifier == "raw_orders"]
    on_it = dataclasses.replace(source, schema="analytics", identifier="customers")
    ctx = dataclasses.replace(ctx, existing_sources=(*ctx.existing_sources, on_it))
    assert team_node(_ref("", "analytics", "customers"), ctx) is None


def test_a_match_by_name_is_a_ref_with_a_caution_and_no_new_source():
    """tw_campaign_finance, mdsfest, jaffle-sl-template: convert with no saved
    production map wrote source('main', ...) for a team model, and declared
    the source again."""
    change = convert(
        "SELECT customer_id, number_of_orders FROM analytics.customers",
        context=_no_production(),
    )
    body = change.models[0].body
    assert "{{ ref('customers') }}" in body and "source(" not in body
    assert change.sources == ()
    assert not [d for d in change.decisions if d.key.startswith("assemble.clean_copy.")]
    record = next(d for d in change.decisions if d.key.startswith("assemble.rewrite_team."))
    assert (
        "CAUTION: The tool has no production project map, so it matched analytics.customers "
        "to customers by the table name only." in record.reason
    )
    assert "CAUTION" in record.plain_reason
