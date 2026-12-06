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
- With no saved production map, the tool knows only the schema of the
  person's target, and a script names the production schema. Then
  `schema.table` with no match by relation matches the one model or seed
  whose table has that name, in any schema, when no source of the team or of
  a package declares that table (issue #101). This is a match by name: the
  record says so (`by_name`).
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
    if len(found) == 1:
        return next(iter(found.values()))
    if found or ctx.production_known:
        return None
    return _by_name(ref, ctx)


def _by_name(ref: TableRef, ctx: ProjectContext) -> TeamRelation | None:
    """The one model or seed of the team whose table is named `ref.name`, or None.

    Only for a read that no declared source covers (`team_node`).
    """
    wanted = (ref.db.casefold(), ref.name.casefold())
    for source in (*ctx.existing_sources, *ctx.package_sources):
        if (source.schema.casefold(), source.identifier.casefold()) == wanted:
            return None
    found = {
        relation.name: relation
        for relation in ctx.team_relations
        if relation.alias.casefold() == ref.name.casefold()
    }
    if len(found) != 1:
        return None
    return next(iter(found.values()))


def by_name(ref: TableRef, ctx: ProjectContext) -> bool:
    """True when `team_node` matched `ref` by name only, with no production map."""
    if ctx.production_known or not ref.db:
        return False
    return not any(
        relation.schema.casefold() == ref.db.casefold()
        and relation.alias.casefold() == ref.name.casefold()
        for relation in ctx.team_relations
    )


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


def seed_sources(ctx: ProjectContext) -> dict[str, tuple[str, str]]:
    """The one source of the team on each seed of the team, by seed name, case-folded.

    Some teams load raw data with `dbt seed` and declare a source on each
    seed table (jaffle-sl-template: `source('ecom', 'raw_stores')`). Their
    models read the seed with source(), so a new model does the same, not
    ref() (issue #101). A source is on a seed when its table name in the
    warehouse is the seed's name. A seed with two such sources gets none: the
    tool cannot choose one of them.
    """
    found: dict[str, list[tuple[str, str]]] = {}
    seeds = {seed.casefold() for seed in ctx.existing_seeds}
    for source in ctx.existing_sources:
        name = source.identifier.casefold()
        if name in seeds:
            found.setdefault(name, []).append((source.source_name, source.table))
    return {name: pairs[0] for name, pairs in found.items() if len(set(pairs)) == 1}
