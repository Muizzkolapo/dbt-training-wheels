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

- The key guard (6.8.1). A reuse must not remove a key column. When a
  column of the model's key comes from the step, and the team model does
  not return the column of the step that it comes from, the team model is
  not offered. The card says why. The same is true when the tool cannot tell
  which columns the team model returns.
- The column guard. When the team model does not return a column that the
  step returns and the model uses, the team model is not offered, and the
  card names the columns.

The reuse check (6.8.2) then compares the step with the team model. It reads
the team model's code with `close.plain_code`: ref() and source() become
relation names, and other Jinja stops the comparison, with a CAUTION. It
compares the WHERE conjuncts of the two (each one normalized: no table
qualifiers, identifiers in one case), and the expression of each column that
the step returns and the model uses. Each difference is one CAUTION line.
GROUP BY, HAVING, QUALIFY, DISTINCT and LIMIT are not compared.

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
from dbtw.core.assemble.keys import proposed_key
from dbtw.core.assemble.layers import team_folders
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
    """

    team: str
    blocked: str
    blocked_plain: str
    cautions: tuple[str, ...]
    plain_cautions: tuple[str, ...]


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


def _key(draft: ModelDraft, dialect: str | None) -> tuple[str, ...]:
    """The key of the model, as its key card proposes it (`keys.proposed_key`).

    The key that the model merges on (its MERGE's ON clause), else the
    proposal that `keys.propose_key` reads off the body. A unique_key that an
    answer to the incremental question names is applied after this card, so
    this guard cannot see it.
    """
    return proposed_key(draft.unique_key, draft.body, dialect)


def _key_from_step(
    draft: ModelDraft,
    step: Step,
    key: tuple[str, ...],
    used: tuple[str, ...] | None,
    dialect: str | None,
) -> dict[str, tuple[str, list[str]]]:
    """The columns of the step that the key comes from: case-folded name ->
    (name, the key columns that come from it).

    Read with sqlglot's column lineage. When the lineage cannot be read, a key
    column comes from the step when the step returns a column of its name.
    """
    found: dict[str, tuple[str, list[str]]] = {}

    def add(column: str, key_column: str) -> None:
        entry = found.setdefault(column.casefold(), (column, []))
        if key_column not in entry[1]:
            entry[1].append(key_column)

    for key_column in key:
        try:
            root = lineage(key_column, draft.body, {}, dialect=dialect)
        except SqlglotError:
            if used is not None and key_column.casefold() in {c.casefold() for c in used}:
                add(key_column, key_column)
            continue
        for node in root.walk():
            column = _step_column_of(node, step)
            if column:
                add(column, key_column)
    return found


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


def check_reuse(draft: ModelDraft, step: Step, team: ModelInfo, dialect: str | None) -> ReuseCheck:
    """The guards and the reuse check of `step` of `draft`, against the team model `team`."""
    model, name = step.model, team.name
    table = qualified_name(step.reads)
    root = _parse(draft.body, dialect)
    if root is None:
        raise ValueError(
            f"the body of {model} does not parse, but `steps_of` found a step in it. "
            "This error is a dbtw bug."
        )
    code = plain_code(team.raw_code)
    team_query = _parse(code, dialect) if code is not None else None
    team_out = _outputs(team_query, _ctes(team_query)) if team_query is not None else None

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

    key = _key(draft, dialect)
    from_step = _key_from_step(draft, step, key, used, dialect) if key else {}

    blocked, blocked_plain = "", ""
    cannot = f"This conversion cannot use {name} for this step."
    here = f"So this tool cannot use {name} here."
    if from_step:
        key_columns = [k for _col, keys in from_step.values() for k in keys]
        the_key = f"the key of {model} ({', '.join(dict.fromkeys(key_columns))})"
        needs = "Your model needs {} to tell one row from another."
        if team_columns is None:
            cols = [col for col, _keys in from_step.values()]
            blocked = (
                f"{cannot} It cannot tell if {name} returns {_listed(cols)}, and {the_key} "
                f"comes from {_them(cols)}."
            )
            blocked_plain = (
                f"This tool cannot tell if your team's {name} has {_the_columns(cols)}. "
                f"{needs.format(_them(cols))} {here}"
            )
        else:
            missing = [col for cf, (col, _keys) in from_step.items() if cf not in team_columns]
            if missing:
                blocked = (
                    f"{cannot} {name} does not return {_listed(missing)}, and {the_key} comes "
                    f"from {_them(missing)}."
                )
                blocked_plain = (
                    f"Your team's {name} does not have {_the_columns(missing)}. "
                    f"{needs.format(_them(missing))} {here}"
                )
    if not blocked and used is not None and team_columns is not None:
        missing = [c for c in used if c.casefold() not in team_columns]
        if missing:
            blocked = (
                f"{cannot} {name} does not return {_listed(missing)}, and your step uses "
                f"{_them(missing)}."
            )
            blocked_plain = (
                f"Your team's {name} does not have {_the_columns(missing)}. Your step uses "
                f"{_them(missing)}. {here}"
            )
    if blocked:
        return ReuseCheck(name, blocked, blocked_plain, (), ())

    if code is None:
        return ReuseCheck(
            name,
            "",
            "",
            (
                f"{CAUTION} The tool cannot compare your step with {name}, because {name} "
                "uses Jinja that the tool does not read.",
            ),
            (
                f"{CAUTION} This tool cannot compare your step with {name}, because {name} "
                "uses template code that this tool does not read.",
            ),
        )
    if team_query is None or not isinstance(team_query, exp.Select):
        line = (
            f"{CAUTION} The tool cannot compare your step with {name}, because the tool "
            f"cannot read the SQL of {name} as one SELECT."
        )
        return ReuseCheck(name, "", "", (line,), (line,))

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
    for column in used or ():
        mine = _expression_of(step_out, column) if step.kind == "cte" else exp.column(column)
        theirs = _expression_of(team_out, column)
        if mine is None or theirs is None or _normal(mine, dialect) == _normal(theirs, dialect):
            continue
        cautions.append(
            f"{CAUTION} Your step {_computes(mine, column, table, dialect)}. "
            f"{name} {_computes(theirs, column, table, dialect)}."
        )
    return ReuseCheck(name, "", "", tuple(cautions), tuple(cautions))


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


def reuse_option(team: str, model: str, table: str) -> Option:
    """Read the team model `team` in place of the step."""
    return Option(
        label=f"reuse {team}",
        kind="accept",
        team_model=team,
        effect=(
            f"{model} reads {team} with ref('{team}') in place of the step. This conversion "
            f"removes the step from {model} and writes no new file for it."
        ),
        plain=(
            f"Your model reads {team}, the clean copy of {table} that your team already has. "
            "This tool makes no new file."
        ),
    )


def reuse_card(
    step: Step, checks: Sequence[ReuseCheck], answers: Mapping[str, Answer]
) -> tuple[Decision, str | None]:
    """The question "Use your team's <model>?" for one step, and the team model the answer chose.

    One card for each step, also when two or more team clean-up models read
    the table: it names each of them and offers each one that the guards
    pass, as its own option. Decline is the default and is always offered,
    so a card whose team models the guards all stop still shows the reason.
    """
    if not checks:
        raise ValueError(
            f"a reuse card for {step.model} names no team model. This error is a dbtw bug."
        )
    model = step.model
    table = qualified_name(step.reads)
    teams = [check.team for check in checks]
    offered = [check for check in checks if not check.blocked]
    options = (
        *(reuse_option(check.team, model, table) for check in offered),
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
    decision = Decision(
        key=f"assemble.{REUSE_KIND}.{model}.{table.casefold()}",
        model=model,
        tier=2,
        action=f"kept the read of {table} inside {model}",
        reason=(
            f"{what_the_step_reads(step)} {have} Each raw table needs one clean copy. Other "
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
