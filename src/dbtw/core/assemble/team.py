"""A table that the script reads and that a model or a seed of the team writes.

A person who is new to dbt copies SQL from the warehouse. The SQL names the
tables as the warehouse shows them: `main.customers`, `analytics.raw_orders`.
When such a table is the table that a model or a seed of the project writes,
the new model must read it with `ref()`. A source on it would declare a table
that dbt builds as a table that something else loads (issues #66 and #67).

The match is by relation, never by guess:

- `schema.table` matches the schema and the alias of the node, case-folded.
- `database.schema.table` matches the database too.
- A bare name matches a seed of the project by name, as a bare name already
  matches a model of the project by name (`resolve.py`).
- Two nodes that write one schema and table (in two databases) match
  nothing: the tool cannot choose one of them.
"""

from __future__ import annotations

from dbtw.core.assemble.types import TableRef
from dbtw.core.context.types import ProjectContext, TeamRelation


def team_node(ref: TableRef, ctx: ProjectContext) -> TeamRelation | None:
    """The model or seed of the team that writes the table `ref` names, or None."""
    if not ref.db and not ref.catalog:
        name = ref.name.casefold()
        seeds = [seed for seed in ctx.existing_seeds if seed.casefold() == name]
        if len(seeds) != 1:
            return None
        return TeamRelation("", "", seeds[0], "seed", seeds[0])
    if not ref.db:
        return None
    found = {
        relation.name: relation
        for relation in ctx.team_relations
        if relation.schema.casefold() == ref.db.casefold()
        and relation.alias.casefold() == ref.name.casefold()
        and (not ref.catalog or relation.database.casefold() == ref.catalog.casefold())
    }
    if len(found) != 1:
        return None
    return next(iter(found.values()))


def team_tables(ctx: ProjectContext) -> frozenset[str]:
    """The qualified names, case-folded, of each table that a team node writes.

    In the spelling of `naming.qualified_name`: `schema.alias`, and
    `database.schema.alias` when the adapter has a database. A read of one
    of them is not a raw table.
    """
    names: set[str] = set()
    for relation in ctx.team_relations:
        names.add(f"{relation.schema}.{relation.alias}".casefold())
        if relation.database:
            names.add(f"{relation.database}.{relation.schema}.{relation.alias}".casefold())
    return frozenset(names)
