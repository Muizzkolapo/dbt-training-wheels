"""The reuse card: "Use your team's <model>?" (spec 6.8.1, 6.8.2, 6.8.6, 16.2 page 6).

A step reads one raw table (`steps.py`). When a team clean-up model already
reads that table, the step can read the team model in place of the raw
table: one clean copy for each raw table. The card offers this, and decline
is the default.

A team clean-up model of a source is a model of this project that reads the
source and is in a clean-up folder, or that reads that source and nothing
else. Package models are not models of this project: the context does not
list them (`context_from_map`).

Two checks run before the card offers a team model:

- The key guard (6.8.1). A reuse must not remove a key column. The key is
  the key that the key card shows, after the answers to the incremental
  question (`keys.proposed_key` of the final model): the caller gives it.
  When a column of the key comes from the step, and the team model does not
  return the column of the step that it comes from, the team model is not
  offered. The card says why. The same is true when the tool cannot tell
  which columns the team model returns. When the tool cannot trace a key
  column to a named column (it comes through a star, or its lineage cannot
  be read), the team model is offered only when it returns that column.
- The column guard. When the team model does not return a column that the
  step returns and the model uses, the team model is not offered, and the
  card names the columns.

The reuse check (6.8.2) then compares the step with the team model. It reads
the team model's code with `close.plain_code`: ref() and source() become
relation names, and other Jinja stops the comparison, with a CAUTION. It
compares the WHERE conjuncts of the two (each one normalized: no table
qualifiers, identifiers in one case), and the expression of each column that
the step returns and the model uses. Each difference is one CAUTION line.
It also compares the clauses that change the rows: DISTINCT, GROUP BY,
HAVING, QUALIFY, a WHERE on a window column, a JOIN, LIMIT (TOP, FETCH FIRST)
and UNION. The order that picks the kept row (the window ORDER BY, and the
query ORDER BY of DISTINCT ON and LIMIT) is part of the clause. Each clause that
is on one side only, or that is different on the two sides, is one CAUTION
line. Where the tool cannot say what the clause does to the rows, the line
says that the tool cannot compare the rows.

Pure: no I/O.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import Node, lineage
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope

from dbtw.core.assemble.close import plain_code
from dbtw.core.assemble.keys import KnownKeys, proposed_key
from dbtw.core.assemble.layers import team_folders
from dbtw.core.assemble.seeds import list_caution
from dbtw.core.assemble.steps import Step, keep_step_option, what_the_step_reads
from dbtw.core.context import ModelInfo, ProjectContext, SourceInfo
from dbtw.core.naming import qualified_name
from dbtw.core.passes.types import Answer, Decision, ModelDraft, Option, Subject

REUSE_KIND = "reuse"
CAUTION = "CAUTION:"
# A team model is read through at most this many CTEs. A chain longer than
# this is not traced, and the columns at its end are not known.
_MAX_DEPTH = 8


def team_clean_ups(source: SourceInfo, ctx: ProjectContext) -> tuple[ModelInfo, ...]:
    """The team clean-up models that read `source`, sorted by name.

    A clean-up model is a model in a clean-up folder (6.6.1), or a model that
    reads this one source and no model, in any folder.
    """
    clean_up = {layer.path for layer in team_folders(ctx)["clean_up"]}
    read = (source.source_name, source.table)
    return tuple(
        sorted(
            (
                model
                for model in ctx.existing_models
                if read in model.reads_sources
                and (
                    model.layer in clean_up
                    or (model.reads_sources == (read,) and not model.reads_models)
                )
            ),
            key=lambda model: model.name,
        )
    )


@dataclass(frozen=True, slots=True)
class _Outputs:
    """The columns that a query returns.

    `names` are the output names in order, as written. `exprs` maps each
    case-folded name to the expression that computes it, followed through
    the query's CTEs. `rest_raw` is True when the query also returns every
    column of a raw table (`SELECT *` over the table), so a name that is not
    in `names` can still be a column, unchanged from the table.
    """

    names: tuple[str, ...]
    exprs: Mapping[str, exp.Expr]
    rest_raw: bool


@dataclass(frozen=True, slots=True)
class ReuseCheck:
    """What the guards and the reuse check found for one team model.

    `blocked` is the reason why the team model is not offered, or "" when it
    is offered. The cautions are empty for a team model that is not offered.
    `after` is what stays true of the model once the reuse is taken, one
    sentence for each caution that still applies then (`Option.after`).
    """

    team: str
    blocked: str
    blocked_plain: str
    cautions: tuple[str, ...]
    plain_cautions: tuple[str, ...]
    after: tuple[str, ...]


def _parse(sql: str, dialect: str | None) -> exp.Query | None:
    try:
        node = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return None
    return node if isinstance(node, exp.Query) else None


def _ctes(query: exp.Query) -> dict[str, exp.Expr]:
    with_ = query.args.get("with_")
    if not isinstance(with_, exp.With):
        return {}
    return {cte.alias.casefold(): cte.this for cte in with_.expressions}


def _sources(select: exp.Select) -> dict[str, exp.Table] | None:
    """The tables of the FROM and the JOINs, by the case-folded name the SELECT reads them by.

    None when a source is not a table (a subquery, a function), because its
    columns are then not known.
    """
    from_ = select.args.get("from_")
    nodes = [from_.this] if isinstance(from_, exp.From) else []
    nodes.extend(join.this for join in select.args.get("joins") or [])
    found: dict[str, exp.Table] = {}
    for node in nodes:
        if not isinstance(node, exp.Table) or not node.name:
            return None
        found[node.alias_or_name.casefold()] = node
    return found


def _cte_of(table: exp.Table, ctes: Mapping[str, exp.Expr]) -> exp.Expr | None:
    if table.db or table.catalog:
        return None
    return ctes.get(table.name.casefold())


def _outputs(query: exp.Expr, ctes: Mapping[str, exp.Expr], depth: int = 0) -> _Outputs | None:
    """The columns that `query` returns, or None when they cannot be known."""
    if depth > _MAX_DEPTH or not isinstance(query, exp.Select):
        return None
    sources = _sources(query)
    if sources is None:
        return None
    names: dict[str, str] = {}
    exprs: dict[str, exp.Expr] = {}
    rest_raw = False
    for projection in query.expressions:
        if _is_star(projection):
            star_of = _star_table(projection, sources)
            if star_of is None:
                return None
            inner = _cte_of(star_of, ctes)
            if inner is None:
                rest_raw = True
                continue
            sub = _outputs(inner, ctes, depth + 1)
            if sub is None:
                return None
            for name in sub.names:
                names.setdefault(name.casefold(), name)
                exprs.setdefault(name.casefold(), sub.exprs[name.casefold()])
            rest_raw = rest_raw or sub.rest_raw
            continue
        name = projection.alias_or_name
        if not name:
            return None
        names[name.casefold()] = name
        exprs[name.casefold()] = _traced(projection.unalias(), sources, ctes, depth)
    return _Outputs(names=tuple(names.values()), exprs=exprs, rest_raw=rest_raw)


def _whole_table(query: exp.Query, team: ModelInfo) -> bool:
    """True when the team model returns every column of the one source that it reads.

    The model reads one source and no model, and its SELECT has a plain `*`
    of that one table: no WITH, no JOIN, and no EXCLUDE, EXCEPT or REPLACE in
    the star. The caller checks that the source is the table of the step
    (`team_clean_ups`).
    """
    if len(team.reads_sources) != 1 or team.reads_models:
        return False
    if not isinstance(query, exp.Select) or query.args.get("with_") is not None:
        return False
    sources = _sources(query)
    if sources is None or len(sources) != 1:
        return False
    stars = [p for p in query.expressions if _is_star(p)]
    # A star with EXCLUDE, REPLACE or RENAME has arguments; a plain star has none.
    return any(not any((p if isinstance(p, exp.Star) else p.this).args.values()) for p in stars)


def _is_star(projection: exp.Expr) -> bool:
    """True for `*` and for `t.*`."""
    return isinstance(projection, exp.Star) or (
        isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star)
    )


def _star_table(projection: exp.Expr, sources: Mapping[str, exp.Table]) -> exp.Table | None:
    """The table that the star `projection` selects from, or None when it cannot be told."""
    if isinstance(projection, exp.Column):
        return sources.get(projection.table.casefold())
    return next(iter(sources.values())) if len(sources) == 1 else None


def _traced(
    expr: exp.Expr, sources: Mapping[str, exp.Table], ctes: Mapping[str, exp.Expr], depth: int
) -> exp.Expr:
    """`expr`, or the expression of the CTE column that `expr` reads unchanged."""
    if not isinstance(expr, exp.Column) or isinstance(expr.this, exp.Star):
        return expr
    if expr.table:
        table = sources.get(expr.table.casefold())
    else:
        table = next(iter(sources.values())) if len(sources) == 1 else None
    inner = _cte_of(table, ctes) if table is not None else None
    if inner is None:
        return expr
    sub = _outputs(inner, ctes, depth + 1)
    if sub is None:
        return expr
    found = sub.exprs.get(expr.name.casefold())
    if found is not None:
        return found
    return exp.column(expr.name) if sub.rest_raw else expr


def _conjuncts(condition: exp.Expr) -> list[exp.Expr]:
    while isinstance(condition, exp.Paren):
        condition = condition.this
    if isinstance(condition, exp.And):
        return [*_conjuncts(condition.left), *_conjuncts(condition.right)]
    return [condition]


def _filters(query: exp.Expr, ctes: Mapping[str, exp.Expr], depth: int = 0) -> list[exp.Expr]:
    """The WHERE conjuncts of `query` and of each CTE that its FROM and JOINs read."""
    if depth > _MAX_DEPTH or not isinstance(query, exp.Select):
        return []
    where = query.args.get("where")
    found = _conjuncts(where.this) if isinstance(where, exp.Where) else []
    for table in (_sources(query) or {}).values():
        inner = _cte_of(table, ctes)
        if inner is not None:
            found.extend(_filters(inner, ctes, depth + 1))
    return found


def _shown(expr: exp.Expr, dialect: str | None) -> str:
    """`expr` as SQL, with no table qualifiers: the two sides name their tables differently."""
    copy = expr.copy()
    for column in list(copy.find_all(exp.Column)):
        for part in ("table", "db", "catalog"):
            column.set(part, None)
    return copy.sql(dialect=dialect)


def _normal(expr: exp.Expr, dialect: str | None) -> str:
    """`expr` as `_shown` writes it, with unquoted identifiers in the dialect's one case."""
    return _shown(normalize_identifiers(expr.copy(), dialect=dialect), dialect)


def _star_used(root: exp.Query, step: Step) -> tuple[str, ...] | None:
    """The columns that the model uses from the CTE of `step`, in first-use order.

    For a CTE that selects `*`: its own projection does not name its columns.
    None when a read of the CTE uses `*`, or a column with no table where the
    SELECT reads two or more tables.
    """
    cte_body = next(
        (cte.this for cte in (root.args["with_"].expressions) if cte.alias == step.name), None
    )
    used: dict[str, str] = {}
    try:
        scopes = traverse_scope(root)
    except SqlglotError:
        return None
    for scope in scopes:
        mine = {
            alias.casefold()
            for alias, (_node, source) in scope.selected_sources.items()
            if isinstance(source, Scope) and source.expression is cte_body
        }
        if not mine:
            continue
        select = scope.expression
        if not isinstance(select, exp.Select):
            return None
        for projection in select.expressions:
            if _is_star(projection) and (
                not isinstance(projection, exp.Column) or projection.table.casefold() in mine
            ):
                return None
        for column in scope.columns:
            if column.table.casefold() in mine or (
                not column.table and len(scope.selected_sources) == 1
            ):
                used.setdefault(column.name.casefold(), column.name)
            elif not column.table:
                return None
    return tuple(used.values())


def reuse_key(draft: ModelDraft, dialect: str | None, known: KnownKeys) -> tuple[str, ...]:
    """The key of `draft` before the answers to its incremental question.

    The key that the model merges on (its MERGE's ON clause), else the
    proposal that `keys.propose_key` reads off the body. The assembler checks
    each card again with the key of the final model, when an answer changes
    the key (`assembler._recheck_reuses`).
    """
    return proposed_key(draft.unique_key, draft.body, dialect, known)


@dataclass(frozen=True, slots=True)
class _KeyLineage:
    """Where the key columns of a model come from, as far as the tool can tell.

    `from_step` maps a case-folded column of the step to (its name, the key
    columns that come from it). `untraced` are the key columns that the tool
    cannot trace to a named column: a star (`o.*`) or lineage that cannot be
    read. Such a column can come from the step.
    """

    from_step: dict[str, tuple[str, list[str]]]
    untraced: tuple[str, ...]


def _key_from_step(
    draft: ModelDraft,
    step: Step,
    key: tuple[str, ...],
    used: tuple[str, ...] | None,
    dialect: str | None,
) -> _KeyLineage:
    """Where the key columns of `draft` come from, for `step`.

    Read with sqlglot's column lineage. When the lineage cannot be read, a key
    column comes from the step when the step returns a column of its name. It
    does not come from the step when the tool knows each column that the
    model uses from the step, and the key column is not one of them. Else it
    is untraced.
    """
    found: dict[str, tuple[str, list[str]]] = {}
    untraced: list[str] = []

    def add(column: str, key_column: str) -> None:
        entry = found.setdefault(column.casefold(), (column, []))
        if key_column not in entry[1]:
            entry[1].append(key_column)

    for key_column in key:
        try:
            root = lineage(key_column, draft.body, {}, dialect=dialect)
        except SqlglotError:
            if used is None:
                untraced.append(key_column)
            elif key_column.casefold() in {c.casefold() for c in used}:
                add(key_column, key_column)
            continue
        traced = False
        for node in root.walk():
            column = _step_column_of(node, step)
            if column:
                add(column, key_column)
                traced = True
        if not traced and any(_untraced_leaf(node) for node in root.walk()):
            untraced.append(key_column)
    return _KeyLineage(found, tuple(untraced))


def _untraced_leaf(node: Node) -> bool:
    """True for a lineage leaf that reads a column that the tool cannot place in a table.

    A leaf whose source is a table is placed. A leaf that reads no column (a
    literal) reads nothing. Any other leaf (a placeholder for a column with
    no table, or a star) is not placed.
    """
    if node.downstream or isinstance(node.source, exp.Table):
        return False
    expression = node.expression
    return isinstance(expression, (exp.Placeholder, exp.Star)) or any(
        True for _ in expression.find_all(exp.Column, exp.Star, exp.Placeholder)
    )


def _step_column_of(node: Node, step: Step) -> str:
    """The column of `step` that a lineage node reads, or "" when it reads another table.

    A CTE step: the node that reads the CTE names it as its reference node.
    Its expression is the CTE's projection, or `*` for a CTE that selects
    `*`; the node name then holds the column. A direct step: the node whose
    source is the step's table, under the step's name.
    """
    name = node.name
    if step.kind == "cte":
        if (node.reference_node_name or "").casefold() != step.name.casefold():
            return ""
        expression = node.expression
        if not isinstance(expression, exp.Star) and expression.alias_or_name:
            return expression.alias_or_name
        return name.rsplit(".", 1)[-1]
    source = node.source
    if not isinstance(source, exp.Table):
        return ""
    if (source.db.casefold(), source.name.casefold()) != (
        step.reads.db.casefold(),
        step.reads.name.casefold(),
    ) or source.alias_or_name.casefold() != step.name.casefold():
        return ""
    return name.rsplit(".", 1)[-1]


def _listed(names: Sequence[str], last: str = "and") -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {last} {names[-1]}"


def _them(names: Sequence[str]) -> str:
    return "it" if len(names) == 1 else "them"


def _the_columns(names: Sequence[str]) -> str:
    return f"the column {names[0]}" if len(names) == 1 else f"the columns {_listed(names)}"


def _are(names: Sequence[str]) -> str:
    return "is" if len(names) == 1 else "are"


def _computed(out: _Outputs | None, columns: Sequence[str]) -> list[str]:
    """The columns of `columns` that the step computes: not a column of the raw table.

    A column is computed when the step returns it from an expression that is
    not a bare column (`date_trunc('month', d) AS month_start`).
    """
    if out is None:
        return []
    return [
        column
        for column in columns
        if (expr := out.exprs.get(column.casefold())) is not None
        and not isinstance(expr, exp.Column)
    ]


def _renamed(name: str, out: _Outputs | None, missing: Sequence[str]) -> tuple[str, str]:
    """The sentences that say which of `missing` the team model returns with another name.

    A team model that selects `akt_rid as actor_id` returns the column
    akt_rid, but not with that name. The tool does not change the names in
    the step, so the guard stops the reuse. The sentence tells the person
    why, so that they do not look for a column that is there. Two empty
    strings when no column of `missing` is renamed.
    """
    if out is None:
        return "", ""
    shown = {n.casefold(): n for n in out.names}
    pairs: list[tuple[str, str]] = []
    for column in missing:
        for cf, expr in out.exprs.items():
            if (
                isinstance(expr, exp.Column)
                and expr.name.casefold() == column.casefold()
                and cf != column.casefold()
            ):
                pairs.append((column, shown[cf]))
                break
    if not pairs:
        return "", ""
    listed = _listed([f"{old} as {new}" for old, new in pairs])
    return (
        f" {name} returns {listed}. The tool does not change the column names in your step.",
        f" Your team's {name} has {_them([old for old, _new in pairs])} with another name: "
        f"{listed}.",
    )


def check_reuse(
    draft: ModelDraft,
    step: Step,
    team: ModelInfo,
    dialect: str | None,
    key: tuple[str, ...],
    *,
    shown: str,
) -> ReuseCheck:
    """The guards and the reuse check of `step` of `draft`, against the team model `team`.

    `key` is the key of the model that the key guard keeps: `reuse_key` of
    the draft, or the key of the final model when an answer changed it.
    `shown` is the name of the model in the texts: the final name once a
    prefix answer renames the draft.
    """
    model, name = shown, team.name
    table = qualified_name(step.reads)
    root = _parse(draft.body, dialect)
    if root is None:
        raise ValueError(
            f"the body of {model} does not parse, but `steps_of` found a step in it. "
            "This error is a dbtw bug."
        )
    code = plain_code(team.raw_code)
    team_query = _parse(code, dialect) if code is not None else None
    team_out = (
        _outputs(_first_select(team_query), _ctes(team_query)) if team_query is not None else None
    )

    team_columns: set[str] | None = None
    if team_out is not None and not team_out.rest_raw:
        team_columns = {n.casefold() for n in team_out.names}
    elif team.columns:
        team_columns = {c.casefold() for c in team.columns}
        if team_out is not None:
            team_columns |= {n.casefold() for n in team_out.names}

    step_out = _outputs(step.body, {}) if step.body is not None else None
    used: tuple[str, ...] | None
    if step.kind == "direct":
        used = step.columns or None
    elif step_out is not None and not step_out.rest_raw:
        used = step_out.names
    else:
        used = _star_used(root, step)

    lineage_of_key = _key_from_step(draft, step, key, used, dialect) if key else None
    from_step = lineage_of_key.from_step if lineage_of_key is not None else {}
    untraced = lineage_of_key.untraced if lineage_of_key is not None else ()
    if team_columns is None and team_query is not None and _whole_table(team_query, team):
        # `SELECT * FROM <the source>`: the team model returns each column of
        # the raw table that the step reads, so each column that the step
        # reads from it (issue #98, nba_raw_team_ratings).
        team_columns = {n.casefold() for n in team_out.names} if team_out is not None else set()
        team_columns |= {c.casefold() for c in used or ()}
        team_columns |= {col.casefold() for col, _keys in from_step.values()}

    blocked, blocked_plain = "", ""
    cannot = f"The tool cannot use {name} for this step."
    here = f"So this tool cannot use {name} here."

    def key_columns_of(columns: Sequence[str]) -> list[str]:
        wanted = {c.casefold() for c in columns}
        return list(
            dict.fromkeys(k for cf, (_col, keys) in from_step.items() if cf in wanted for k in keys)
        )

    def the_key_columns(keys: Sequence[str]) -> str:
        noun = "the key column" if len(keys) == 1 else "the key columns"
        return f"{noun} {_listed(keys)} of {model}"

    def come(keys: Sequence[str]) -> str:
        return "comes" if len(keys) == 1 else "come"

    needs = "Your model needs {} to tell one row from another."
    if from_step:
        if team_columns is None:
            cols = [col for col, _keys in from_step.values()]
            keys = key_columns_of(cols)
            blocked = (
                f"{cannot} It cannot tell if {name} returns {_listed(cols)}, and "
                f"{the_key_columns(keys)} {come(keys)} from {_them(cols)}."
            )
            blocked_plain = (
                f"This tool cannot tell if your team's {name} has {_the_columns(cols)}. "
                f"{needs.format(_them(cols))} {here}"
            )
        else:
            missing = [col for cf, (col, _keys) in from_step.items() if cf not in team_columns]
            if missing:
                keys = key_columns_of(missing)
                renamed, plain_renamed = _renamed(name, team_out, missing)
                blocked = (
                    f"{cannot} {name} does not return {_listed(missing)}, and "
                    f"{the_key_columns(keys)} {come(keys)} from {_them(missing)}.{renamed}"
                )
                blocked_plain = (
                    f"Your team's {name} does not have {_the_columns(missing)}."
                    f"{plain_renamed} {needs.format(_them(missing))} {here}"
                )
    if not blocked and untraced:
        # 6.8.1: a reuse must not remove a key column. When the tool cannot
        # tell where a key column comes from, the team model must return it.
        # When the tool cannot tell what the team model returns either, the
        # tool cannot tell, so it does not offer the team model.
        lacking = (
            list(untraced)
            if team_columns is None
            else [k for k in untraced if k.casefold() not in team_columns]
        )
        if lacking:
            where = f"It cannot tell if {the_key_columns(lacking)} {come(lacking)} from {table}"
            plain_where = (
                f"This tool cannot tell if {_the_columns(lacking)} of your model "
                f"{come(lacking)} from {table}"
            )
            if team_columns is None:
                blocked = (
                    f"{cannot} {where}, and it cannot tell if {name} returns {_listed(lacking)}."
                )
                blocked_plain = (
                    f"{plain_where}, or if your team's {name} has {_them(lacking)}. "
                    f"{needs.format(_them(lacking))} {here}"
                )
            else:
                blocked = f"{cannot} {where}, and {name} does not return {_listed(lacking)}."
                blocked_plain = (
                    f"{plain_where}. Your team's {name} does not have {_them(lacking)}. "
                    f"{needs.format(_them(lacking))} {here}"
                )
    if not blocked and used is not None and team_columns is not None:
        missing = [c for c in used if c.casefold() not in team_columns]
        computed = _computed(step_out, missing)
        if computed and len(computed) == len(missing):
            # The columns are the person's own: the step computes them. A
            # reuse removes the step, and the computation with it (issue #78).
            blocked = (
                f"{cannot} Your step computes {_listed(computed)}, and {model} uses "
                f"{_them(computed)}. A reuse removes the step, and {_listed(computed)} with it."
            )
            blocked_plain = (
                f"Your SQL makes {_the_columns(computed)} in this part. If this tool reads "
                f"your team's {name} in place of the part, {_them(computed)} {_are(computed)} "
                f"gone. {here}"
            )
        elif missing:
            renamed, plain_renamed = _renamed(name, team_out, missing)
            blocked = (
                f"{cannot} {name} does not return {_listed(missing)}, and your step uses "
                f"{_them(missing)}.{renamed}"
            )
            blocked_plain = (
                f"Your team's {name} does not have {_the_columns(missing)}.{plain_renamed} "
                f"Your step uses {_them(missing)}. {here}"
            )
    if blocked:
        return ReuseCheck(name, blocked, blocked_plain, (), (), ())

    if code is None:
        line = (
            f"{CAUTION} The tool cannot compare your step with {name}, because {name} "
            "uses Jinja that the tool does not read."
        )
        return ReuseCheck(
            name,
            "",
            "",
            (line,),
            (
                f"{CAUTION} This tool cannot compare your step with {name}, because {name} "
                "uses template code that this tool does not read.",
            ),
            (_pasted(line),),
        )
    if isinstance(team_query, exp.SetOperation):
        line = _cannot_compare_rows(name, name, _set_operation(team_query))
        return ReuseCheck(name, "", "", (line,), (_plain(line),), (_pasted(line),))
    if team_query is None or not isinstance(team_query, exp.Select):
        line = (
            f"{CAUTION} The tool cannot compare your step with {name}, because the tool "
            f"cannot read the SQL of {name} as one SELECT."
        )
        return ReuseCheck(name, "", "", (line,), (line,), (_pasted(line),))

    cautions: list[str] = []
    step_filters = _filters(step.body, {}) if step.body is not None else []
    team_filters = _filters(team_query, _ctes(team_query))
    step_normal = {_normal(f, dialect) for f in step_filters}
    team_normal = {_normal(f, dialect) for f in team_filters}
    for condition in step_filters:
        if _normal(condition, dialect) not in team_normal:
            cautions.append(
                f"{CAUTION} Your step keeps only rows where `{_shown(condition, dialect)}`. "
                f"{name} keeps all of them."
            )
    for condition in team_filters:
        if _normal(condition, dialect) not in step_normal:
            cautions.append(
                f"{CAUTION} {name} keeps only rows where `{_shown(condition, dialect)}`. "
                "Your step keeps all of them."
            )

    step_rows = _row_clauses(step.body, _ctes(step.body), dialect) if step.body is not None else []
    team_rows = _row_clauses(team_query, _ctes(team_query), dialect)
    cautions.extend(_row_cautions(step_rows, team_rows, name))

    if used is None:
        cautions.append(
            f"{CAUTION} The tool cannot tell which columns {model} uses from {table}. "
            f"Make sure that {name} returns each of them."
        )
    elif team_columns is None:
        cautions.append(
            f"{CAUTION} The tool cannot tell which columns {name} returns. Make sure that "
            "it returns each column that your step uses."
        )
    # Each caution so far stays true after the reuse, said of the pasted SQL.
    after = [_pasted(line) for line in cautions]
    # The columns that the rest of the model reads from the step. A direct
    # read names them (`used`). None: the tool cannot tell.
    reads = used if step.kind == "direct" else _star_used(root, step)
    read = None if reads is None else {c.casefold() for c in reads}
    for column in used or ():
        mine = _expression_of(step_out, column) if step.kind == "cte" else exp.column(column)
        theirs = _expression_of(team_out, column)
        if mine is None or theirs is None or _normal(mine, dialect) == _normal(theirs, dialect):
            continue
        cautions.append(
            f"{CAUTION} Your step {_computes(mine, column, table, dialect)}. "
            f"{name} {_computes(theirs, column, table, dialect)}."
        )
        pasted = f"The pasted SQL {_computes(mine, column, table, dialect)}."
        if read is None:
            after.append(f"{name} {_computes(theirs, column, table, dialect)}. {pasted}")
        elif column.casefold() in read:
            after.append(
                f"{model} reads {column} from {name}, which "
                f"{_computes(theirs, column, table, dialect)}. {pasted}"
            )
        # Else the model does not read the column, and after the reuse the
        # difference reaches nothing (persona round 5, V4).
    return ReuseCheck(
        name, "", "", tuple(cautions), tuple(_plain(c) for c in cautions), tuple(after)
    )


def _pasted(line: str) -> str:
    """A CAUTION line as it stays true after the reuse: the step is gone, so
    the line names the pasted SQL, and it has no label."""
    said = line.removeprefix(f"{CAUTION} ")
    return said.replace("Your step", "The pasted SQL").replace("your step", "the pasted SQL")


def _plain(line: str) -> str:
    """The plain register of a CAUTION line: the tool is "this tool"."""
    return line.replace("The tool ", "This tool ")


@dataclass(frozen=True, slots=True)
class _RowClause:
    """A clause that changes the rows of a query.

    `clause` is its SQL name, as the card shows it. `signature` is the
    clause normalized, so that the same clause on the two sides compares
    equal. `keeps` says what the clause does to the rows ("keeps one row for
    each id"), or is "" when the tool cannot say.
    """

    clause: str
    signature: str
    keeps: str


def _first_select(query: exp.Query) -> exp.Query:
    """The first SELECT of a UNION, INTERSECT or EXCEPT, which names its columns; else `query`."""
    while isinstance(query, exp.SetOperation) and isinstance(query.this, exp.Query):
        query = query.this
    return query


def _set_operation(query: exp.SetOperation) -> str:
    if isinstance(query, exp.Intersect):
        return "INTERSECT"
    if isinstance(query, exp.Except):
        return "EXCEPT"
    return "UNION"


def _names(exprs: Sequence[exp.Expr], dialect: str | None) -> str:
    """The expressions as a list for a sentence: a column by its name, other SQL in backticks."""
    shown = [e.name if isinstance(e, exp.Column) else f"`{_shown(e, dialect)}`" for e in exprs]
    return _listed(list(dict.fromkeys(shown)))


def _signature(clause: str, exprs: Sequence[exp.Expr], dialect: str | None) -> str:
    return clause + ":" + ",".join(sorted({_normal(e, dialect) for e in exprs}))


_ONE_ROW_FUNCTIONS = (exp.RowNumber,)


def _one_row_per(condition: exp.Expr) -> exp.Window | None:
    """The window of `ROW_NUMBER() OVER (PARTITION BY ...) = 1` (or `<= 1`, `< 2`).

    That condition keeps one row for each partition. None for any other
    condition, and for a window with no PARTITION BY: the tool cannot say
    which rows it keeps.
    """
    while isinstance(condition, exp.Paren):
        condition = condition.this
    if not isinstance(condition, (exp.EQ, exp.LTE, exp.LT)):
        return None
    window, bound = condition.this, condition.expression
    if not isinstance(window, exp.Window) or not isinstance(bound, exp.Literal):
        return None
    if not isinstance(window.this, _ONE_ROW_FUNCTIONS):
        return None
    wanted = "2" if isinstance(condition, exp.LT) else "1"
    if bound.is_string or bound.this != wanted:
        return None
    if not window.args.get("partition_by"):
        return None
    return window


def _order_terms(
    order: exp.Expr | None, skip: Sequence[exp.Expr], dialect: str | None
) -> list[exp.Ordered]:
    """The terms of the ORDER BY `order`, less the leading expressions in `skip`.

    DISTINCT ON sorts by its own expressions first, and only the terms after
    them decide which row of each group it keeps.
    """
    if not isinstance(order, exp.Order):
        return []
    skipped = {_normal(e, dialect) for e in skip}
    return [
        term
        for term in order.expressions
        if isinstance(term, exp.Ordered) and _normal(term.this, dialect) not in skipped
    ]


def _order_signature(terms: Sequence[exp.Ordered], dialect: str | None) -> str:
    return ",".join(
        f"{_normal(term.this, dialect)} {'DESC' if term.args.get('desc') else 'ASC'}"
        for term in terms
    )


def _single_order(terms: Sequence[exp.Ordered]) -> tuple[str, str] | None:
    """("highest" or "lowest", the column) for an order by one column; else None."""
    if len(terms) != 1 or not isinstance(terms[0].this, exp.Column):
        return None
    term = terms[0]
    return ("highest" if term.args.get("desc") else "lowest", term.this.name)


def _shown_order(terms: Sequence[exp.Ordered], dialect: str | None) -> str:
    return ", ".join(_shown(term, dialect) for term in terms)


def _one_row_clause(
    clause: str,
    partition: Sequence[exp.Expr],
    terms: Sequence[exp.Ordered],
    dialect: str | None,
) -> _RowClause:
    """A clause that keeps one row for each `partition`, the first in the order `terms`."""
    each = _names(partition, dialect)
    single = _single_order(terms)
    if single is not None:
        keeps = f"keeps the row with the {single[0]} {single[1]} for each {each}"
    elif terms:
        keeps = f"keeps the first row in the order `{_shown_order(terms, dialect)}` for each {each}"
    else:
        keeps = f"keeps any one row for each {each}"
    return _RowClause(
        clause,
        f"{_signature(clause, partition, dialect)}:{_order_signature(terms, dialect)}",
        keeps,
    )


def _window_clause(clause: str, condition: exp.Expr, dialect: str | None) -> _RowClause:
    """A filter on a window function: QUALIFY, or WHERE on a window column of a CTE."""
    window = _one_row_per(condition)
    if window is None:
        return _RowClause(clause, f"{clause}:{_normal(condition, dialect)}", "")
    partition = list(window.args.get("partition_by") or [])
    return _one_row_clause(
        clause, partition, _order_terms(window.args.get("order"), (), dialect), dialect
    )


def _limit_clause(
    clause: str, count: exp.Expr | None, terms: Sequence[exp.Ordered], dialect: str | None
) -> _RowClause:
    """LIMIT, TOP or FETCH FIRST `count` rows, in the order `terms`."""
    shown = count.sql(dialect=dialect) if count is not None else ""
    signature = f"LIMIT:{shown}:{_order_signature(terms, dialect)}"
    if not isinstance(count, exp.Literal) or count.is_string:
        return _RowClause(clause, signature, "")
    single = _single_order(terms)
    if single is not None:
        keeps = f"keeps only the {shown} rows with the {single[0]} {single[1]}"
    elif terms:
        keeps = f"keeps only the first {shown} rows in the order `{_shown_order(terms, dialect)}`"
    else:
        keeps = f"keeps only {shown} rows"
    return _RowClause(clause, signature, keeps)


def _window_columns(
    sources: Mapping[str, exp.Table], ctes: Mapping[str, exp.Expr]
) -> dict[str, exp.Window]:
    """The window columns of the CTEs that a SELECT reads: case-folded name -> window."""
    found: dict[str, exp.Window] = {}
    for table in sources.values():
        inner = _cte_of(table, ctes)
        if not isinstance(inner, exp.Select):
            continue
        for projection in inner.expressions:
            if isinstance(projection, exp.Alias) and isinstance(projection.this, exp.Window):
                found[projection.alias.casefold()] = projection.this
    return found


def _window_filters(
    query: exp.Select,
    sources: Mapping[str, exp.Table],
    ctes: Mapping[str, exp.Expr],
    dialect: str | None,
) -> list[_RowClause]:
    """Each WHERE condition of `query` on a window column of a CTE that it reads.

    `WHERE rn = 1` over a CTE with `ROW_NUMBER() OVER (...) AS rn` keeps one
    row for each partition, as QUALIFY does. The WHERE check compares only
    `rn = 1`, so the window is compared here.
    """
    where = query.args.get("where")
    windows = _window_columns(sources, ctes)
    if not isinstance(where, exp.Where) or not windows:
        return []
    found: list[_RowClause] = []
    for condition in _conjuncts(where.this):
        columns = [c for c in condition.find_all(exp.Column) if c.name.casefold() in windows]
        if not columns:
            continue
        resolved = condition.copy()
        for column in list(resolved.find_all(exp.Column)):
            window = windows.get(column.name.casefold())
            if window is not None:
                column.replace(window.copy())
        found.append(_window_clause("a window function", resolved, dialect))
    return found


def _row_clauses(
    query: exp.Expr, ctes: Mapping[str, exp.Expr], dialect: str | None, depth: int = 0
) -> list[_RowClause]:
    """The clauses that change the rows of `query`, and of each CTE that its FROM and JOINs read."""
    if isinstance(query, exp.SetOperation):
        operation = _set_operation(query)
        return [_RowClause(operation, operation, "")]
    if depth > _MAX_DEPTH or not isinstance(query, exp.Select):
        return []
    found: list[_RowClause] = []
    distinct = query.args.get("distinct")
    if isinstance(distinct, exp.Distinct):
        on = distinct.args.get("on")
        if on is not None:
            exprs = list(on.expressions) if isinstance(on, exp.Tuple) else [on]
            terms = _order_terms(query.args.get("order"), exprs, dialect)
            found.append(_one_row_clause("DISTINCT ON", exprs, terms, dialect))
        else:
            found.append(
                _RowClause(
                    "DISTINCT", "DISTINCT", "removes each row that is the same as another row"
                )
            )
    group = query.args.get("group")
    if isinstance(group, exp.Group):
        exprs = list(group.expressions)
        # `GROUP BY 1` names a column by its position, and ROLLUP, CUBE and
        # GROUPING SETS make more than one level of groups: the tool cannot
        # say which rows such a clause keeps.
        positional = any(isinstance(e, exp.Literal) for e in exprs)
        levels = any(group.args.get(k) for k in ("grouping_sets", "cube", "rollup"))
        if exprs and not positional and not levels:
            found.append(
                _RowClause(
                    "GROUP BY",
                    _signature("GROUP BY", exprs, dialect),
                    f"keeps one row for each {_names(exprs, dialect)}",
                )
            )
        else:
            found.append(_RowClause("GROUP BY", f"GROUP BY:{group.sql(dialect=dialect)}", ""))
    having = query.args.get("having")
    if isinstance(having, exp.Having):
        found.append(
            _RowClause(
                "HAVING",
                f"HAVING:{_normal(having.this, dialect)}",
                f"keeps only the groups where `{_shown(having.this, dialect)}`",
            )
        )
    qualify = query.args.get("qualify")
    if isinstance(qualify, exp.Qualify):
        found.append(_window_clause("QUALIFY", qualify.this, dialect))
    for join in query.args.get("joins") or []:
        side = (join.side or "").upper()
        kind = (join.kind or "").upper()
        joined = join.this
        if not side and kind in ("", "INNER") and join.args.get("on") is not None:
            target = _qualified_table(joined) if isinstance(joined, exp.Table) else "a subquery"
            found.append(
                _RowClause(
                    "JOIN",
                    f"JOIN:{target.casefold()}:{_normal(join.args['on'], dialect)}",
                    f"keeps only the rows that have a match in {target}",
                )
            )
        else:
            label = f"{side or kind} JOIN".strip() if (side or kind) else "JOIN"
            found.append(_RowClause(label, f"{label}:{join.sql(dialect=dialect)}", ""))
    order_terms = _order_terms(query.args.get("order"), (), dialect)
    limit = query.args.get("limit")
    if isinstance(limit, exp.Limit):
        clause = "TOP" if dialect == "tsql" else "LIMIT"
        found.append(_limit_clause(clause, limit.expression, order_terms, dialect))
    fetch = query.args.get("fetch")
    if isinstance(fetch, exp.Fetch):
        found.append(_limit_clause("FETCH FIRST", fetch.args.get("count"), order_terms, dialect))
    sources = _sources(query)
    if sources is None:
        found.append(_RowClause("a subquery in its FROM", "subquery", ""))
        return found
    found.extend(_window_filters(query, sources, ctes, dialect))
    for table in sources.values():
        inner = _cte_of(table, ctes)
        if inner is not None:
            found.extend(_row_clauses(inner, ctes, dialect, depth + 1))
    return found


def _qualified_table(table: exp.Table) -> str:
    """`table` as `schema.name` (or the name alone), the way the card names a table."""
    return ".".join(part for part in (table.catalog, table.db, table.name) if part)


def _cannot_compare_rows(team: str, who: str, clause: str) -> str:
    return (
        f"{CAUTION} The tool cannot compare the rows of your step and {team}, because "
        f"{who} uses {clause}."
    )


def _row_cautions(
    step_rows: Sequence[_RowClause], team_rows: Sequence[_RowClause], team: str
) -> list[str]:
    """One CAUTION line for each kind of row clause that is not the same on the two sides."""
    kinds = list(dict.fromkeys([r.clause for r in team_rows] + [r.clause for r in step_rows]))
    lines: list[str] = []
    for kind in kinds:
        mine = [r for r in step_rows if r.clause == kind]
        theirs = [r for r in team_rows if r.clause == kind]
        if {r.signature for r in mine} == {r.signature for r in theirs}:
            continue
        unknown = [("your step", r) for r in mine if not r.keeps] + [
            (team, r) for r in theirs if not r.keeps
        ]
        if unknown:
            lines.append(_cannot_compare_rows(team, unknown[0][0], kind))
            continue
        parts = [f"{team} {r.keeps} ({kind})." for r in theirs]
        parts += [f"Your step {r.keeps} ({kind})." for r in mine]
        if not mine:
            parts.append(f"Your step does not use {kind}.")
        if not theirs:
            parts.append(f"{team} does not use {kind}.")
        lines.append(f"{CAUTION} " + " ".join(parts))
    return lines


def _expression_of(outputs: _Outputs | None, column: str) -> exp.Expr | None:
    if outputs is None:
        return None
    found = outputs.exprs.get(column.casefold())
    if found is not None:
        return found
    return exp.column(column) if outputs.rest_raw else None


def _computes(expr: exp.Expr, column: str, table: str, dialect: str | None) -> str:
    if _normal(expr, dialect) == _normal(exp.column(column), dialect):
        return f"reads {column} as it is in {table}"
    return f"computes {column} as `{_shown(expr, dialect)}`"


def reuse_option(team: str, model: str, table: str, after: tuple[str, ...]) -> Option:
    """Read the team model `team` in place of the step. `after`: `ReuseCheck.after`."""
    return Option(
        label=f"reuse {team}",
        kind="accept",
        team_model=team,
        after=after,
        effect=(
            f"{model} reads {team} with ref('{team}') in place of the step. The tool "
            f"removes the step from {model} and writes no new file for it."
        ),
        plain=(
            f"Your model reads {team}, the clean copy of {table} that your team already has. "
            "This tool makes no new file."
        ),
    )


def reuse_card(
    step: Step,
    checks: Sequence[ReuseCheck],
    answers: Mapping[str, Answer],
    lists: tuple[str, ...],
    *,
    shown: str,
) -> tuple[Decision, str | None]:
    """The question "Use your team's <model>?" for one step, and the team model the answer chose.

    `shown` is the name of the model in the texts, and `step.model`, the
    name of the draft, is in the key: a prefix answer renames the model, and
    the held answer keeps its key.

    One card for each step, also when two or more team clean-up models read
    the table: it names each of them and offers each one that the guards
    pass, as its own option. Decline is the default and is always offered,
    so a card whose team models the guards all stop still shows the reason.

    `lists` names the fixed lists in the step that seed cards offer
    (`seeds.lists_in_step`). An accepted reuse removes the step and those
    cards, so a card that offers a team model says so in a CAUTION.
    """
    if not checks:
        raise ValueError(
            f"a reuse card for {step.model} names no team model. This error is a dbtw bug."
        )
    model = shown
    table = qualified_name(step.reads)
    teams = [check.team for check in checks]
    offered = [check for check in checks if not check.blocked]
    options = (
        *(reuse_option(check.team, model, table, check.after) for check in offered),
        keep_step_option(model),
    )
    if len(teams) == 1:
        have = f"Your team already has {teams[0]}, a clean-up model that reads {table}."
        plain_have = f"Your team already has a clean copy of {table}: {teams[0]}."
    else:
        have = (
            f"Your team already has {len(teams)} clean-up models that read {table}: "
            f"{_listed(teams)}."
        )
        plain_have = (
            f"Your team already has {len(teams)} clean copies of {table}: {_listed(teams)}."
        )
    accept = ""
    if len(offered) == 1:
        team = offered[0].team
        accept = f" If you accept, {model} reads {team} with ref('{team}') in place of the step."
    elif offered:
        accept = f" If you accept one of them, {model} reads it with ref() in place of the step."
    blocked = "".join(f" {check.blocked}" for check in checks if check.blocked)
    blocked_plain = "".join(f" {check.blocked_plain}" for check in checks if check.blocked)
    cautions = "".join(f" {line}" for check in offered for line in check.cautions)
    plain_cautions = "".join(f" {line}" for check in offered for line in check.plain_cautions)
    if offered and lists:
        caution, plain_caution = list_caution(lists, None)
        cautions += f" {caution}"
        plain_cautions += f" {plain_caution}"
    decision = Decision(
        key=f"assemble.{REUSE_KIND}.{step.model}.{table.casefold()}",
        model=step.model,
        tier=2,
        action=f"kept the read of {table} inside {model}",
        reason=(
            f"{what_the_step_reads(step, model)} {have} Each raw table needs one clean copy. Other "
            "models read that copy with ref(), so the raw table is cleaned in one place."
            f"{accept}{blocked} If you decline, the step stays inside {model}.{cautions}"
        ),
        plain_reason=(
            f"{plain_have} To reuse means to read a clean copy that your team already has, "
            "and not to tidy the raw table again. Each raw table needs only one clean copy."
            f"{blocked_plain} If you say no, "
            f"your SQL stays as you wrote it.{plain_cautions}"
        ),
        source_file="",
        line_start=0,
        line_end=0,
        question=f"Use your team's {_listed(teams, 'or')}?",
        plain_question=f"Use your team's {_listed(teams, 'or')}?",
        options=options,
        chosen=options[-1].label,
        subject=Subject(table=table, columns=(), candidates=()),
    )
    answer = answers.get(decision.key)
    taken = next(
        (o for o in options if o.kind == "accept" and answer and o.label == answer.label), None
    )
    if taken is None:
        # A label that no option carries is refused later, by the check of
        # every answer against `answerable_decisions`.
        return decision, None
    return (
        dataclasses.replace(
            decision,
            action=f"{model} reads {taken.team_model} in place of its read of {table}",
            chosen=taken.label,
        ),
        taken.team_model,
    )
