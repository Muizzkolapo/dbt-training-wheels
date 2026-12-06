"""The steps of a model, and how one step becomes a model of its own.

A step is a part of the person's SQL that reads one raw table and nothing
else, so a clean copy of that table (a staging model) can replace it
(spec 6.8.5, 7.2 step 5). Two shapes are steps:

- a CTE of the top-level `WITH` whose whole body, subqueries included,
  reads exactly one table one time, and reads no CTE;
- a direct read of a table in the FROM or a JOIN of the main SELECT.

The table must be one that a source declaration can name: written with a
schema and without a database, not a database system table, not a table
that this change builds or writes, and not a relation that two declared
sources share. A read of a model that the project already has is never a
step: the script names such a model without a schema, and a qualified read
is never matched to a project model (`resolve.py`).

These are not steps, and stay in the model as written:

- a model that is itself a clean copy, because its whole body reads one
  table one time. A clean copy of a clean copy changes nothing;
- a CTE with a column list (`WITH o (a, b) AS ...`) or a recursive `WITH`,
  because the lift would lose the column names or the recursion;
- a direct read whose columns name the schema (`raw.orders.id`), because
  the lift replaces the table and those columns would then name nothing.

Pure: no I/O. Order is body order, so the cards and their keys are the
same on every run.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.system_tables import is_system_read
from dbtw.core.assemble.types import TableRef
from dbtw.core.context import ProjectContext
from dbtw.core.naming import is_external_read, qualified_name, same_identifier
from dbtw.core.passes.types import ModelDraft, Option

StepKind = Literal["cte", "direct"]


@dataclass(frozen=True, slots=True)
class Step:
    """One step of the model `model`.

    `name` is the CTE name for a CTE step, and for a direct step the name
    that the main SELECT reads the table by: its alias, or the table name
    when it has none. `body` is the CTE's query, and None for a direct step.
    `columns` are the columns that the model uses from a direct step's
    table, in the order of their first use. Empty for a CTE step, and empty
    for a direct step when the model uses `*` from the table or uses a
    column that cannot be matched to one table: the clean copy then selects
    every column.
    """

    model: str
    name: str
    kind: StepKind
    reads: TableRef
    body: exp.Query | None
    columns: tuple[str, ...] = ()


def _ref(table: exp.Table) -> TableRef:
    return TableRef(catalog=table.catalog, db=table.db, name=table.name)


def _quoted(identifier: exp.Expr | None) -> bool:
    return isinstance(identifier, exp.Identifier) and bool(identifier.quoted)


def _liftable(
    table: exp.Table,
    built: Collection[str],
    declared: Collection[tuple[str, str]],
    dialect: str | None,
) -> bool:
    """True when a source declaration can name `table` and no part of this change builds it."""
    if not table.name or not table.db or table.catalog:
        return False
    ref = _ref(table)
    if is_system_read(ref, dialect):
        return False
    if qualified_name(ref).casefold() in built:
        return False
    return (ref.db.casefold(), ref.name.casefold()) not in declared


def _shared_relations(ctx: ProjectContext) -> frozenset[tuple[str, str]]:
    """The relations that two or more declared sources read, case-folded.

    `_source_entries` leaves a read of such a relation as written, because it
    cannot choose a source. A clean copy of it could not choose either.
    """
    seen: dict[tuple[str, str], int] = {}
    for source in ctx.existing_sources:
        key = (source.schema.casefold(), source.identifier.casefold())
        seen[key] = seen.get(key, 0) + 1
    return frozenset(key for key, count in seen.items() if count > 1)


def steps_of(
    draft: ModelDraft,
    ctx: ProjectContext,
    dialect: str | None,
    *,
    built: Collection[str] = frozenset(),
) -> tuple[Step, ...]:
    """The steps of `draft`, in body order. See the module docstring for the rules.

    `built` holds the qualified names, case-folded, of the tables that this
    change builds or writes. A read of one of them is not a raw table.
    """
    try:
        node = sqlglot.parse_one(draft.body, read=dialect)
    except SqlglotError:
        return ()
    if not isinstance(node, exp.Query):
        return ()
    every_read = [t for t in node.find_all(exp.Table) if is_external_read(t)]
    if len(every_read) < 2:
        return ()
    shared = _shared_relations(ctx)
    steps: list[Step] = []
    with_ = node.args.get("with_")
    if isinstance(with_, exp.With) and not with_.args.get("recursive"):
        for cte in with_.expressions:
            step = _cte_step(draft.name, cte, built, shared, dialect)
            if step is not None:
                steps.append(step)
    if isinstance(node, exp.Select):
        steps.extend(_direct_steps(draft.name, node, built, shared, dialect))
    return tuple(steps)


def lone_step(
    draft: ModelDraft,
    ctx: ProjectContext,
    dialect: str | None,
    *,
    built: Collection[str] = frozenset(),
) -> Step | None:
    """The one direct step of a model that reads one raw table and groups its rows, or None.

    Such a model is not a clean copy: it keeps one row for each group, not
    one row for each row of the table. So when a team clean-up model already
    reads the table, the model can read that team model in its place (issue
    #98, nba-monte-carlo: a GROUP BY over raw.nba_team_ratings, and the team
    has nba_raw_team_ratings). Only the reuse card asks for this step. A
    clean copy of the one table of a model is not offered: the model would
    then be a GROUP BY of one clean copy, which is one more file for little.

    The table is read once, in the FROM of the main SELECT, with no WITH.
    """
    try:
        node = sqlglot.parse_one(draft.body, read=dialect)
    except SqlglotError:
        return None
    if not isinstance(node, exp.Select) or node.args.get("with_") is not None:
        return None
    every_read = [t for t in node.find_all(exp.Table) if is_external_read(t)]
    if len(every_read) != 1 or not _groups(node):
        return None
    steps = _direct_steps(draft.name, node, built, _shared_relations(ctx), dialect)
    return steps[0] if len(steps) == 1 else None


def _groups(select: exp.Select) -> bool:
    """True when `select` groups rows: GROUP BY, DISTINCT or an aggregate outside a window."""
    if select.args.get("group") is not None or select.args.get("distinct") is not None:
        return True
    return any(
        agg.find_ancestor(exp.Window) is None
        for projection in select.expressions
        for agg in projection.find_all(exp.AggFunc)
    )


def _cte_step(
    model: str,
    cte: exp.CTE,
    built: Collection[str],
    shared: Collection[tuple[str, str]],
    dialect: str | None,
) -> Step | None:
    alias = cte.args.get("alias")
    if not isinstance(alias, exp.TableAlias) or alias.columns:
        return None
    query = cte.this
    if not isinstance(query, exp.Query):
        return None
    tables = list(query.find_all(exp.Table))
    if len(tables) != 1:
        return None
    (table,) = tables
    if not is_external_read(table) or not _liftable(table, built, shared, dialect):
        return None
    return Step(model=model, name=cte.alias, kind="cte", reads=_ref(table), body=query)


def _read_name(table: exp.Table) -> tuple[str, bool]:
    """The name that the SELECT reads `table` by, and whether it was quoted."""
    alias = table.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.this is not None:
        return alias.name, _quoted(alias.this)
    return table.name, _quoted(table.this)


def _main_sources(select: exp.Select) -> list[exp.Expr]:
    from_ = select.args.get("from_")
    sources: list[exp.Expr] = [from_.this] if isinstance(from_, exp.From) else []
    sources.extend(join.this for join in select.args.get("joins") or [])
    return sources


def _main_columns(select: exp.Select) -> list[exp.Column]:
    """Every column of the main SELECT, outside the `WITH`, in the order written."""
    with_ = select.args.get("with_")
    return [
        column
        for column in select.find_all(exp.Column, bfs=False)
        if with_ is None or not _inside(column, with_)
    ]


def _inside(node: exp.Expr, ancestor: exp.Expr) -> bool:
    parent = node.parent
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.parent
    return False


def _direct_steps(
    model: str,
    select: exp.Select,
    built: Collection[str],
    shared: Collection[tuple[str, str]],
    dialect: str | None,
) -> list[Step]:
    sources = _main_sources(select)
    columns = _main_columns(select)
    # A column with no table can belong to any table of the SELECT, or to a
    # table of a subquery. So no table's columns are then known.
    unknown = _star_of_all(select) or any(not c.table for c in columns)
    steps: list[Step] = []
    for source in sources:
        if not isinstance(source, exp.Table) or not is_external_read(source):
            continue
        if not _liftable(source, built, shared, dialect):
            continue
        if any(_names_schema_of(c, source) for c in columns):
            continue
        name, quoted = _read_name(source)
        mine = [
            c
            for c in columns
            if c.table and same_identifier(c.table, _quoted(c.args.get("table")), name, quoted)
        ]
        used: tuple[str, ...] = ()
        # A subquery that reads the same table reads the clean copy too
        # (`_point_direct_read`), and its columns are not in `mine`. So the
        # clean copy then keeps every column (issue #98).
        again = bool(_other_reads(select, source))
        if not unknown and not again and not any(isinstance(c.this, exp.Star) for c in mine):
            used = tuple(dict.fromkeys(c.name for c in mine))
        steps.append(
            Step(model=model, name=name, kind="direct", reads=_ref(source), body=None, columns=used)
        )
    return steps


def _other_reads(select: exp.Select, source: exp.Table) -> list[exp.Table]:
    """The other reads of the table of `source` in `select`, outside the `WITH`.

    For example the read in `WHERE season = (SELECT MAX(season) FROM raw.elo)`.
    A read inside the `WITH` belongs to a WITH part, which is a step of its own.
    """
    with_ = select.args.get("with_")
    main = {id(s) for s in _main_sources(select)}
    return [
        table
        for table in select.find_all(exp.Table)
        if id(table) not in main
        and is_external_read(table)
        and _ref(table) == _ref(source)
        and (with_ is None or not _inside(table, with_))
    ]


def _names_schema_of(column: exp.Column, table: exp.Table) -> bool:
    """True when `column` names the table by its schema too (`raw.orders.id`)."""
    return bool(column.db) and column.table.casefold() == table.name.casefold()


def _star_of_all(select: exp.Select) -> bool:
    """True when the main SELECT projects a bare `*`, which takes every column of every table."""
    return any(isinstance(e, exp.Star) for e in select.expressions)


def what_the_step_reads(step: Step, model: str) -> str:
    """One sentence that says what `step` reads.

    The clean-copy card, the reuse card and the sql page open with it.
    `model` is the name of the model as the person sees it: a prefix answer
    can rename the model after the step was found, and `step.model` keeps
    the name of the draft, which only the keys use.
    """
    table = qualified_name(step.reads)
    if step.kind == "cte":
        return (
            f"The WITH part {step.name} in {model} reads one raw table, {table}, and nothing else."
        )
    return f"{model} reads the raw table {table} directly in its main SELECT, not in a WITH part."


def clean_copy_option(new_name: str, model: str, folder: str, table: str, declared: bool) -> Option:
    """Make the clean copy: the step becomes the clean-up model `new_name`."""
    declaration = "" if declared else f" {table} gets a source declaration."
    return Option(
        label="make a clean copy",
        kind="accept",
        effect=(
            f"The tool writes {new_name} in {folder}/, with the step as its SELECT. "
            f"{model} reads {new_name} with ref('{new_name}'). A .yml entry names "
            f"{new_name}.{declaration}"
        ),
        plain=(
            f"A new file, {new_name}.sql, holds the clean copy of {table}. "
            f"{model} reads the clean copy."
        ),
    )


def keep_step_option(model: str) -> Option:
    """Keep the step in the model, as written (spec 6.8.6). The default."""
    return Option(
        label="keep the step in the model",
        kind="decline",
        effect=(
            f"The step stays inside {model} as written. {model} refers to no file for the step."
        ),
        plain="Your SQL stays as you wrote it. This tool makes no new file for this step.",
    )


def lift(
    draft: ModelDraft,
    step: Step,
    new_name: str,
    *,
    dialect: str | None,
    materialization: str,
    keep: Sequence[str] = (),
) -> tuple[ModelDraft, ModelDraft]:
    """The step as a draft of its own, and `draft` reading it by `new_name`.

    A CTE step: the new draft's body is the CTE's SELECT. The parent drops
    the CTE, and each read of the CTE becomes a read of `new_name` under the
    CTE's name as an alias (or under the alias that the read had), so every
    column reference still resolves. A direct step: the new draft selects
    `step.columns` (every column when that is empty) from the table, and the
    parent reads `new_name` under the alias that the table had, or under the
    table name when it had no alias. `keep` is the key of the table that a
    team test checks (`keys.known_keys`): the new draft selects it too, so the
    key card of the clean copy can offer it (issue #98).

    The new draft comes from no statement of its own, so its
    `source_indices` is empty. A Decision that names a statement belongs to
    the parent, which keeps them all.
    """
    if step.kind == "cte":
        if step.body is None:
            raise ValueError(
                f"the CTE step {step.name} of {step.model} carries no body. "
                "`steps_of` gives a body to each CTE step. This error is a dbtw bug."
            )
        body = step.body.sql(dialect=dialect, pretty=True)
    else:
        body = _direct_body(step, dialect, keep)
    new = ModelDraft(
        name=new_name,
        qualified_name=new_name,
        identity=("", "", new_name.casefold()),
        body=body,
        materialization=materialization,
        grants=(),
        source_indices=(),
        leading_comments=(),
    )
    return new, replace_step(draft, step, new_name, dialect=dialect)


def replace_step(draft: ModelDraft, step: Step, name: str, *, dialect: str | None) -> ModelDraft:
    """`draft` with `step` removed, and a read of the model `name` in its place.

    A CTE step: the CTE goes, and each read of it reads `name` under the
    CTE's name as an alias (or under the alias that the read had). A direct
    step: the read of the table reads `name` under the alias that the table
    had, or under the table name when it had no alias. So every column
    reference still resolves. `name` is written without a schema, so the
    resolve step reads it as a model of the project and renders `ref()`.
    """
    node = sqlglot.parse_one(draft.body, read=dialect)
    if step.kind == "cte":
        _lift_cte(node, step.name, name)
    else:
        _point_direct_read(node, step, name)
    return ModelDraft(
        name=draft.name,
        qualified_name=draft.qualified_name,
        identity=draft.identity,
        body=node.sql(dialect=dialect, pretty=True),
        materialization=draft.materialization,
        grants=draft.grants,
        source_indices=draft.source_indices,
        leading_comments=draft.leading_comments,
        folded_indices=draft.folded_indices,
        incremental_strategy=draft.incremental_strategy,
        unique_key=draft.unique_key,
    )


def _direct_body(step: Step, dialect: str | None, keep: Sequence[str] = ()) -> str:
    table = exp.Table(this=exp.to_identifier(step.reads.name), db=exp.to_identifier(step.reads.db))
    used = {name.casefold() for name in step.columns}
    columns = [*[name for name in keep if name.casefold() not in used], *step.columns]
    projections: list[exp.Expr] = (
        [exp.column(name) for name in columns] if step.columns else [exp.Star()]
    )
    return exp.select(*projections).from_(table).sql(dialect=dialect, pretty=True)


def _point_direct_read(node: exp.Expr, step: Step, new_name: str) -> None:
    select = node if isinstance(node, exp.Select) else None
    for source in _main_sources(select) if select is not None else []:
        if (
            isinstance(source, exp.Table)
            and _ref(source) == step.reads
            and _read_name(source)[0] == step.name
        ):
            assert select is not None
            for read in [source, *_other_reads(select, source)]:
                alias = read.args.get("alias")
                read.set("this", exp.to_identifier(new_name))
                read.set("db", None)
                read.set("catalog", None)
                if not isinstance(alias, exp.TableAlias):
                    read.set("alias", exp.TableAlias(this=exp.to_identifier(step.reads.name)))
            return
    raise ValueError(
        f"{step.model} has no read of {qualified_name(step.reads)} named {step.name}. "
        "`steps_of` found the step in this body. This error is a dbtw bug."
    )


def _lift_cte(node: exp.Expr, name: str, new_name: str) -> None:
    """Remove the CTE `name` from the top-level `WITH`, and read `new_name` in its place.

    The reads of the CTE are found while the CTE is still in scope: a table
    named `name` that is not an external read then reads some CTE of that
    name. Once the CTE is removed, the ones that read it become external
    reads, and the ones that read a nested CTE of the same name do not. Only
    the first become reads of `new_name`, under `name` as their alias unless
    they had one. The `WITH` goes when it holds no CTE.
    """
    with_ = node.args.get("with_")
    if not isinstance(with_, exp.With):
        raise ValueError(f"the body has no WITH that holds {name}. This error is a dbtw bug.")
    (cte,) = [c for c in with_.expressions if c.alias == name]
    cte_quoted = _quoted(cte.args["alias"].this)
    reads_a_cte = [
        table
        for table in node.find_all(exp.Table)
        if not table.db
        and not table.catalog
        and same_identifier(table.name, _quoted(table.this), name, cte_quoted)
        and not is_external_read(table)
    ]
    kept = [c for c in with_.expressions if c is not cte]
    with_.set("expressions", kept)
    if not kept:
        node.set("with_", None)
    for table in reads_a_cte:
        if not is_external_read(table):
            continue
        alias = table.args.get("alias")
        table.set("this", exp.to_identifier(new_name))
        if not isinstance(alias, exp.TableAlias):
            table.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
