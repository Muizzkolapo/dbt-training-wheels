"""Team models that already have a measure of a new model (spec 6.8.3). Pure.

The check reads SQL text and the project map, and nothing else: no
warehouse, no dbt run.

The rule:

1. A measure is one of `sum`, `count`, `avg`, `min`, `max` or
   `count(distinct ...)` over one plain column, and the column is traced to
   one column of one source table. `count(*)`, an aggregate over an
   expression, an aggregate inside a window (`OVER`, `KEEP`) and an
   aggregate with `FILTER (WHERE ...)` are not measures, also when
   `IGNORE NULLS` stands between them. `IGNORE NULLS`, `RESPECT NULLS` and
   `WITHIN GROUP` remove no row, so a measure keeps them.
2. A column is traced through the FROM and JOIN of its own SELECT. A
   qualified column follows its alias. A column with no qualifier is traced
   only when the SELECT reads one table. A CTE, a derived table and a model
   step are traced through their output column of the same name, when that
   output is a plain column or comes from a `*`. A computed output stops the
   trace. A CTE name is looked up in the nearest WITH that the table can
   see. Through a `*`: a column that `REPLACE` computes stops the trace; a
   column that `RENAME` makes is traced to its old name, and the old name no
   longer comes from that `*`; a column that `EXCLUDE` or `EXCEPT` removes
   does not come from that `*`. The trace does not end at exactly one source table, the
   aggregate is not a measure. The tool does not guess.
3. The measures of the change come from the SQL of each model of the change
   (`AssembledModel.body`), as the engine wrote it. A column that a model
   reads from another model of the change is traced through the SQL of that
   model. A column that a model reads from a team model (`ref()` of a model
   that the change does not carry) is not traced. A model of the change
   whose SQL does not parse adds no measure.
4. The measures of a team model come from its `raw_code`. A column is traced
   to a `source()` call in that code, or through one `ref()` of a team
   model, and in that model's `raw_code` to a `source()` call. Two models
   away is not traced. The `source()` and `ref()` calls are what dbt builds
   `reads_sources` and `reads_models` from, so the code is the one record
   read: two records of one fact would add a check that no test can fail.
5. A team model has a measure when it has the same aggregate over the same
   column of the same source table. Column names compare case-insensitively.
   Source names and table names compare as dbt names, exactly.
6. Jinja: the change's SQL holds the Jinja that this conversion wrote.
   `source()` and `ref()` are read, and other Jinja (`var()`) becomes a
   neutral name. In team code, `config()` writes nothing and is removed.
   A team model with any other Jinja is skipped: a macro can write any SQL.
   A team model whose code does not parse is skipped. Neither is an error.
7. All SQL is parsed in the dialect of the change (`change.dialect`, the
   dialect of the script). The project context does not record a dialect.
8. The result has at most one row for each team model, with its first
   measure in text order. The rows are in team model name order.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.types import ProjectChange
from dbtw.core.context import ModelInfo, ProjectContext

_SOURCE = re.compile(
    r"\{\{\s*source\(\s*(['\"])(?P<source>[^'\"]+)\1\s*,\s*(['\"])(?P<table>[^'\"]+)\3\s*\)\s*\}\}"
)
_REF = re.compile(r"\{\{\s*ref\(\s*(['\"])(?P<name>[^'\"]+)\1\s*\)\s*\}\}")
_CONFIG = re.compile(r"\{\{-?\s*config\(.*?\)\s*-?\}\}", re.DOTALL)
_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)
_ANY_JINJA = re.compile(r"\{\{|\{%|\{#")

# Table names that stand for a Jinja call in the parsed SQL. They are plain
# identifiers, so that every dialect parses them.
_SOURCE_MARK = "dbtw_source_"
_REF_MARK = "dbtw_ref_"
_NEUTRAL = "dbtw_jinja"

_AGGREGATES: tuple[tuple[type[exp.Expr], str], ...] = (
    (exp.Sum, "sum"),
    (exp.Count, "count"),
    (exp.Avg, "avg"),
    (exp.Min, "min"),
    (exp.Max, "max"),
)

# What sqlglot 30 can put around an aggregate call. FILTER keeps only some
# rows, and OVER (or Oracle's KEEP, which sqlglot reads as a window) makes the
# call a window: neither is the plain measure. IGNORE NULLS and RESPECT NULLS
# remove no row from sum, count, avg, min or max, which skip NULLs already.
# WITHIN GROUP orders the rows and removes none.
_WRAPPERS = (exp.Filter, exp.Window, exp.IgnoreNulls, exp.RespectNulls, exp.WithinGroup)

# A CTE that reads a CTE that reads ... A real model is far from this depth.
_MAX_DEPTH = 16

# (source name, table name, case-folded column).
_Origin = tuple[str, str, str]
# Traces a column of a model that `ref()` names: (model name, column, depth).
_RefTrace = Callable[[str, str, int], "_Origin | None"]


@dataclass(frozen=True, slots=True)
class ExistingMeasure:
    """A team model that already has a measure of a model of this change."""

    model: str  # the team model's name
    path: str  # the team model's project-root-relative .sql path
    measure: str  # for example "sum(amount)"


@dataclass(frozen=True, slots=True)
class _Code:
    """One model's SQL, parsed, with its Jinja calls as table names."""

    tree: exp.Expr
    sources: Mapping[str, tuple[str, str]]  # table name -> (source name, table)
    refs: Mapping[str, str]  # table name -> model name


def _read(sql: str, dialect: str | None, *, team: bool) -> _Code | None:
    """`sql` parsed, or None when it does not parse (or, in team code, holds other Jinja)."""
    sources: dict[str, tuple[str, str]] = {}
    refs: dict[str, str] = {}

    def source(match: re.Match[str]) -> str:
        name = f"{_SOURCE_MARK}{len(sources)}"
        sources[name] = (match["source"], match["table"])
        return name

    def ref(match: re.Match[str]) -> str:
        name = f"{_REF_MARK}{len(refs)}"
        refs[name] = match["name"]
        return name

    out = _REF.sub(ref, _SOURCE.sub(source, sql))
    if team:
        out = _CONFIG.sub("", out)
        if _ANY_JINJA.search(out):
            return None
    else:
        out = _JINJA.sub(_NEUTRAL, out)
    try:
        tree = sqlglot.parse_one(out, read=dialect)
    except SqlglotError:
        return None
    return _Code(tree, sources, refs)


def _relations(select: exp.Select) -> dict[str, exp.Expr]:
    """What the FROM and the JOINs of `select` read, by case-folded alias."""
    nodes: list[exp.Expr] = []
    from_ = select.args.get("from_")
    if isinstance(from_, exp.From):
        nodes.append(from_.this)
    nodes.extend(join.this for join in select.args.get("joins") or [])
    return {node.alias_or_name.casefold(): node for node in nodes}


def _trace(
    code: _Code, select: exp.Select, column: exp.Column, follow: _RefTrace, depth: int
) -> _Origin | None:
    """The source column that `column`, read in `select`, comes from, or None."""
    if depth > _MAX_DEPTH:
        return None
    relations = _relations(select)
    name = column.name.casefold()
    qualifier = column.table.casefold()
    if qualifier:
        node = relations.get(qualifier)
    elif len(relations) == 1:
        (node,) = relations.values()
    else:
        return None
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select):
        return _through(code, node.this, name, follow, depth + 1)
    if not isinstance(node, exp.Table) or node.db or node.catalog:
        return None
    cte = _cte(node)
    if cte is not None:
        return _through(code, cte, name, follow, depth + 1)
    table = node.name
    if table in code.sources:
        source_name, source_table = code.sources[table]
        return (source_name, source_table, name)
    if table in code.refs:
        return follow(code.refs[table], name, depth + 1)
    return None


def _cte(table: exp.Table) -> exp.Expr | None:
    """The query of the CTE that `table` names, from the nearest WITH that it can see."""
    name = table.name.casefold()
    node = table.parent
    while node is not None:
        with_ = node.args.get("with_") if isinstance(node, exp.Query) else None
        if isinstance(with_, exp.With):
            for cte in with_.expressions:
                if cte.alias.casefold() == name:
                    return cte.this
        node = node.parent
    return None


def _from_star(star: exp.Star, name: str, table: str) -> tuple[bool, exp.Column | None]:
    """Whether `star` returns the output `name`, and the input column that it reads.

    The column is None when the star computes the output (`REPLACE`), or when a
    `RENAME` names something that is not a plain column.
    """
    for replaced in star.args.get("replace") or []:
        if replaced.alias_or_name.casefold() == name:
            return True, None
    if any(c.name.casefold() == name for c in star.args.get("except_") or []):
        return False, None
    for renamed in star.args.get("rename") or []:
        old = renamed.this
        if renamed.alias_or_name.casefold() == name:
            return True, exp.column(old.name, table=table) if isinstance(old, exp.Column) else None
        if isinstance(old, exp.Column) and old.name.casefold() == name:
            return False, None
    return True, exp.column(name, table=table)


def _through(
    code: _Code, query: exp.Expr, name: str, follow: _RefTrace, depth: int
) -> _Origin | None:
    """The source column of the output `name` of `query`, or None."""
    if not isinstance(query, exp.Select):
        return None
    stars: list[exp.Column | None] = []
    for projection in query.expressions:
        star, table = projection, ""
        if isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
            star, table = projection.this, projection.table
        if isinstance(star, exp.Star):
            returns, column = _from_star(star, name, table)
            if returns:
                stars.append(column)
        elif projection.alias_or_name.casefold() == name:
            inner = projection.this if isinstance(projection, exp.Alias) else projection
            if not isinstance(inner, exp.Column):
                return None
            return _trace(code, query, inner, follow, depth)
    if len(stars) != 1 or stars[0] is None:
        return None
    return _trace(code, query, stars[0], follow, depth)


def _plain(agg: exp.Expr) -> bool:
    """False when a wrapper of `agg` keeps only some rows (`FILTER`) or makes it a window."""
    node = agg.parent
    while isinstance(node, _WRAPPERS):
        if isinstance(node, (exp.Filter, exp.Window)):
            return False
        node = node.parent
    return True


def _measures(code: _Code, follow: _RefTrace) -> Iterator[tuple[str, _Origin]]:
    """Each (aggregate, source column) of `code` whose column traces to one source column."""
    for agg in code.tree.find_all(exp.AggFunc):
        func = next((name for kind, name in _AGGREGATES if type(agg) is kind), None)
        select = agg.find_ancestor(exp.Select)
        if func is None or select is None or not _plain(agg):
            continue
        arg = agg.this
        if isinstance(arg, exp.Distinct):
            if func != "count" or len(arg.expressions) != 1:
                continue
            func, arg = "count distinct", arg.expressions[0]
        if not isinstance(arg, exp.Column) or isinstance(arg.this, exp.Star):
            continue
        origin = _trace(code, select, arg, follow, 0)
        if origin is not None:
            yield func, origin


def _no_ref(_model: str, _column: str, _depth: int) -> _Origin | None:
    return None


def _shown(func: str, column: str) -> str:
    if func == "count distinct":
        return f"count(distinct {column})"
    return f"{func}({column})"


def _change_measures(change: ProjectChange) -> set[tuple[str, _Origin]]:
    codes = {m.name: _read(m.body, change.dialect, team=False) for m in change.models}

    def follow(model: str, column: str, depth: int) -> _Origin | None:
        code = codes.get(model)
        if code is None:
            return None
        return _through(code, code.tree, column, follow, depth)

    found: set[tuple[str, _Origin]] = set()
    for code in codes.values():
        if code is not None:
            found.update(_measures(code, follow))
    return found


def _team_measures(
    info: ModelInfo, by_name: Mapping[str, ModelInfo], dialect: str | None
) -> set[tuple[str, _Origin]]:
    """The measures of the team model `info`, directly or through one model that it reads."""
    code = _read(info.raw_code, dialect, team=True)
    if code is None:
        return set()

    def follow(model: str, column: str, depth: int) -> _Origin | None:
        read = by_name.get(model)
        read_code = None if read is None else _read(read.raw_code, dialect, team=True)
        if read_code is None:
            return None
        return _through(read_code, read_code.tree, column, _no_ref, depth)

    return set(_measures(code, follow))


def existing_measures(change: ProjectChange, ctx: ProjectContext) -> tuple[ExistingMeasure, ...]:
    """The team models that already have a measure of a model of `change`.

    In team model name order, at most one row for each team model. Empty when
    none has one.
    """
    ours = _change_measures(change)
    by_name = {m.name: m for m in ctx.existing_models}
    found: list[ExistingMeasure] = []
    for info in sorted(ctx.existing_models, key=lambda m: m.name):
        shared = sorted(
            _shown(func, origin[2])
            for func, origin in _team_measures(info, by_name, change.dialect)
            if (func, origin) in ours
        )
        if shared:
            found.append(ExistingMeasure(info.name, info.path, shared[0]))
    return tuple(found)
