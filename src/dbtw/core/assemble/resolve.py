"""Resolves table references to dbt ref()/source() targets, or an honest unresolved.

Pure name-mapping: no I/O, no sqlglot, no parsing. The qualification rule is the
whole point — a qualified reference (`ref.db` and/or `ref.catalog` non-empty)
carries a schema and/or catalog the author actually wrote, so it is only ever
matched against things that carry the same parts (a draft's `qualified_name`,
built the identical `catalog.db.name` way, or — when a schema is present — a
declared/proposed source's `(schema, table)` key). It never falls back to
bare-name matching against an unqualified draft or an unqualified existing
model, because that bare name might belong to something else entirely in the
target project (the slice-4 Critical: `raw.orders` is not `models/orders.sql`).
An unqualified reference has no schema to look a source up by, so it never
matches a source either.

Two field, not one, carry qualification. `ref.catalog` alone (Snowflake's
`mydb..orders`, parsed as catalog="mydb", db="") is still qualified: it must
never bare-name-match a draft or an existing model, but it also has no schema
to look a source up by, so its only path to resolution is the qualified_name
match; otherwise it is unresolved. Treating `ref.db` as the sole qualification
signal reopens exactly the bug class this module exists to close, just via the
catalog field instead of the schema field.

A *schema-and-catalog*-qualified reference (both non-empty, e.g. `prod.raw.orders`)
has exactly the same problem one level up: a source declaration is keyed by
`(source_name, table)` only — sources.yml has no catalog/database field — so
matching one by `(ref.db, ref.name)` alone, discarding `ref.catalog`, would
silently treat `prod.raw.orders` and `dev.raw.orders` as the same source.
There is no safe source declaration for a catalog-qualified reference, so it
stays unresolved rather than risk merging two different catalogs' tables.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from dbtw.core.assemble.types import TableRef
from dbtw.core.context.types import TeamRelation
from dbtw.core.naming import is_qualified, qualified_name

ResolutionKind = Literal["ref", "seed", "source", "cross_ref", "unresolved"]


@dataclass(frozen=True, slots=True)
class Resolution:
    """What a single TableRef resolved to, and why."""

    ref: TableRef
    kind: ResolutionKind
    # final model name (kind == "ref"); seed name (kind == "seed"); table name
    # (kind == "source"); the other project's model name (kind == "cross_ref");
    # "" otherwise
    target: str
    source_name: str  # the source block name (kind == "source" only); "" otherwise
    reason: str  # names the evidence behind the resolution
    # The dbt project that builds `target` (kind == "cross_ref" only), for
    # dbt's two-argument `ref('project', 'model')`. A field of its own rather
    # than `source_name` reused: the two mean different things to the thing
    # that renders them, and one field carrying either would be a rewrite
    # deciding which by looking at `kind` -- exactly the guessing this module
    # exists to remove.
    project: str = ""


def resolve_references(
    refs: tuple[TableRef, ...],
    draft_to_final: Mapping[str, str],
    qualified_to_final: Mapping[str, str],
    existing_models: frozenset[str],
    declared_sources: Mapping[tuple[str, str], tuple[str, str]],
    proposed_sources: Mapping[tuple[str, str], str],
    elsewhere: Mapping[str, tuple[str, str]] = {},
    seeds: frozenset[str] = frozenset(),
    team: Mapping[tuple[str, str, str], TeamRelation] = {},
    declared_in_database: Mapping[tuple[str, str, str], tuple[str, str]] = {},
    seed_sources: Mapping[str, tuple[str, str]] = {},
) -> tuple[Resolution, ...]:
    """`elsewhere` maps a table's bare name to the (project, model) the reader
    has chosen to read it from instead of declaring it as their own source.

    Only tables they have chosen: a name match with somebody else's model is
    a proposal, never an action, because two projects can call two different
    tables the same thing. The assembler records the proposal as a question
    and puts what it finds here only once that question has been answered.
    It is checked first, ahead of every other rule, for the same reason: an
    answer that lost to a source declaration would be an answer discarded in
    silence.

    `team` maps a reference, as `(catalog, db, name)`, to the model or seed of
    this project that writes its table (`team.team_node`). A draft of this
    change that writes the same table comes first: the change builds it.

    `declared_in_database` maps (database, schema, identifier), case-folded,
    to the one declared source that reads that relation. A read with a
    database (`raw_dev.shop.orders`) is found there (issue #73).

    `seed_sources` maps the name of a seed of the team, case-folded, to the
    one source of the team that reads that seed's table (`team.seed_sources`).
    A read of such a seed is that source() call: the team reads its seeds
    through that source, and its rule says so (issue #101).
    """
    return tuple(
        _resolve_one(
            ref,
            draft_to_final=draft_to_final,
            qualified_to_final=qualified_to_final,
            existing_models=existing_models,
            declared_sources=declared_sources,
            proposed_sources=proposed_sources,
            elsewhere=elsewhere,
            seeds=seeds,
            team=team,
            declared_in_database=declared_in_database,
            seed_sources=seed_sources,
        )
        for ref in refs
    )


def _resolve_one(
    ref: TableRef,
    *,
    draft_to_final: Mapping[str, str],
    qualified_to_final: Mapping[str, str],
    existing_models: frozenset[str],
    declared_sources: Mapping[tuple[str, str], tuple[str, str]],
    proposed_sources: Mapping[tuple[str, str], str],
    elsewhere: Mapping[str, tuple[str, str]] = {},
    seeds: frozenset[str] = frozenset(),
    team: Mapping[tuple[str, str, str], TeamRelation] = {},
    declared_in_database: Mapping[tuple[str, str, str], tuple[str, str]] = {},
    seed_sources: Mapping[str, tuple[str, str]] = {},
) -> Resolution:
    chosen = elsewhere.get(ref.name.casefold())
    if chosen is not None:
        project, model = chosen
        return Resolution(
            ref=ref,
            kind="cross_ref",
            target=model,
            source_name="",
            reason=f"read from the {project} project's own model, as answered",
            project=project,
        )

    qualified = is_qualified(ref)

    if not qualified and ref.name in seeds:
        return Resolution(
            ref=ref,
            kind="seed",
            target=ref.name,
            source_name="",
            reason="reads a seed that this change adds",
        )

    if qualified:
        key = qualified_name(ref)
        final = qualified_to_final.get(key)
        if final is not None:
            return Resolution(
                ref=ref,
                kind="ref",
                target=final,
                source_name="",
                reason="matches a model that the tool builds",
            )

        written_by = team.get((ref.catalog, ref.db, ref.name))
        if written_by is not None:
            return _team_resolution(ref, written_by, seed_sources)

        if not ref.db:
            # Catalog-only (e.g. Snowflake's mydb..orders): qualified, so it
            # never bare-name-matches a draft or existing model, but there is
            # no schema to look a source up by either — its only path to
            # resolution was the qualified_name match above.
            return Resolution(
                ref=ref,
                kind="unresolved",
                target="",
                source_name="",
                reason=f"reference to {key} needs a schema to declare it as a source",
            )

        if ref.catalog:
            # Both catalog and schema present (e.g. prod.raw.orders). A source
            # is found by its database too, so that prod.raw.orders and
            # dev.raw.orders never collapse onto one source() call (FINDING 2,
            # one level up). dbt fills the database of each source, from the
            # YAML or from the target (issue #73).
            found = declared_in_database.get(
                (ref.catalog.casefold(), ref.db.casefold(), ref.name.casefold())
            )
            if found is not None:
                declared_name, declared_table = found
                return Resolution(
                    ref=ref,
                    kind="source",
                    target=declared_table,
                    source_name=declared_name,
                    reason="declared as a source in the target project, in this database",
                )
            return Resolution(
                ref=ref,
                kind="unresolved",
                target="",
                source_name="",
                reason=(
                    f"no source of the target project reads {key} in this database, "
                    "so this reference stays as written"
                ),
            )

        # A declared source is found by the relation it reads (schema and
        # table, case-folded), and the call names the dbt source and its table.
        declared = declared_sources.get((ref.db.casefold(), ref.name.casefold()))
        if declared is not None:
            declared_name, declared_table = declared
            return Resolution(
                ref=ref,
                kind="source",
                target=declared_table,
                source_name=declared_name,
                reason="declared as a source in the target project",
            )
        source_key = (ref.db, ref.name)
        source_name = proposed_sources.get(source_key)
        if source_name is not None:
            return Resolution(
                ref=ref,
                kind="source",
                target=ref.name,
                source_name=source_name,
                reason="proposed as a source for this change",
            )

        return Resolution(
            ref=ref,
            kind="unresolved",
            target="",
            source_name="",
            reason=f"qualified reference to {key} matches no draft or source",
        )

    final = draft_to_final.get(ref.name)
    if final is not None:
        return Resolution(
            ref=ref,
            kind="ref",
            target=final,
            source_name="",
            reason="matches a model that the tool builds",
        )

    if ref.name in existing_models:
        return Resolution(
            ref=ref,
            kind="ref",
            target=ref.name,
            source_name="",
            reason="matches an existing model in the target project",
        )

    written_by = team.get((ref.catalog, ref.db, ref.name))
    if written_by is not None:
        return _team_resolution(ref, written_by, seed_sources)

    return Resolution(
        ref=ref,
        kind="unresolved",
        target="",
        source_name="",
        reason=f"unqualified reference to {ref.name} has no schema to match a source by",
    )


def _team_resolution(
    ref: TableRef, node: TeamRelation, seed_sources: Mapping[str, tuple[str, str]] = {}
) -> Resolution:
    """`ref()` of the team's model or seed that writes the table of `ref`.

    A seed that the team reads through a source of its own is that source()
    call (`seed_sources`).
    """
    named = qualified_name(ref) or ref.name
    declared = seed_sources.get(node.name.casefold()) if node.kind == "seed" else None
    if declared is not None:
        source_name, table = declared
        return Resolution(
            ref=ref,
            kind="source",
            target=table,
            source_name=source_name,
            reason=(
                f"{named} is the table of the seed {node.name} of your team, and your team "
                f"reads it with source('{source_name}', '{table}')"
            ),
        )
    if node.kind == "seed":
        return Resolution(
            ref=ref,
            kind="seed",
            target=node.name,
            source_name="",
            reason=f"{named} is the table of the seed {node.name} of your team",
        )
    return Resolution(
        ref=ref,
        kind="ref",
        target=node.name,
        source_name="",
        reason=f"{named} is the table that the model {node.name} of your team writes",
    )
