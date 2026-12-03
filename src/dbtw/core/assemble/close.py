"""Team models that compute the same aggregate of the same source column. Pure.

The check reads SQL text and nothing else: no warehouse, no dbt run. Each
model is read as one parsed query, with `{{ ref('x') }}` written as `x` and
`{{ source('s', 't') }}` written as `s.t`. Those two calls are the only Jinja
that this check reads.

What it reads, and what it does not:

- A team model with any other Jinja (`{{`, `{%`, `{#`) is skipped and is
  named by `unchecked_team_models`. A macro can write any SQL, and the check
  does not guess what it writes. A model whose SQL does not parse is skipped
  and named the same way.
- The team code is parsed in the dialect of the script (`change.dialect`).
  The project context does not record the dialect of the project's
  warehouse, so the script's dialect is the only dialect that is known. A
  team model that parses only in another dialect is named as unchecked.
- A column resolves to its table through the FROM and JOIN aliases of the
  same SELECT. A column with no alias counts only when the SELECT reads one
  table.
- A CTE is followed one level: a column read from a CTE resolves through the
  projection of that CTE, when the projection is a plain column of one
  table. A deeper CTE, a derived table, and a computed projection are skipped.
- The aggregates are sum, count, avg, min, max and count distinct, over one
  column. `count(*)` has no column and is skipped.

The models of this change are read the same way. Their bodies carry Jinja
that this conversion wrote (`var()`, `config()`), and that Jinja is replaced
by a neutral name: it cannot change which aggregate of which column a model
computes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.types import ProjectChange
from dbtw.core.context import ProjectContext

_REF = re.compile(r"\{\{\s*ref\(\s*(['\"])(?P<name>[^'\"]+)\1\s*\)\s*\}\}")
_SOURCE = re.compile(
    r"\{\{\s*source\(\s*(['\"])(?P<source>[^'\"]+)\1\s*,\s*(['\"])(?P<table>[^'\"]+)\3\s*\)\s*\}\}"
)
_OTHER_JINJA = re.compile(r"\{\{|\{%|\{#")
_OWN_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)

_AGGREGATES: tuple[tuple[type[exp.Expr], str], ...] = (
    (exp.Sum, "sum"),
    (exp.Count, "count"),
    (exp.Avg, "avg"),
    (exp.Min, "min"),
    (exp.Max, "max"),
)

# (function, column, table), all case-folded.
_Measure = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class CloseModel:
    """One model of this change and a team model that computes the same thing."""

    model: str  # final name of the model of this change
    team_model: str  # name of the model the team already has
    measure: str  # e.g. "sum(amount) from raw.orders"


def plain_code(code: str) -> str | None:
    """The code with ref and source written as table names, or None when
    other Jinja remains.

    The one reader of a team model's code. The reuse check (`reuse.py`) reads
    a team model with it too."""
    out = _SOURCE.sub(lambda m: f"{m['source']}.{m['table']}", code)
    out = _REF.sub(lambda m: m["name"], out)
    return None if _OTHER_JINJA.search(out) else out


def _parsed(sql: str, dialect: str | None) -> exp.Expr | None:
    """`sql` parsed in `dialect`, or None when it does not parse."""
    try:
        return sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return None


def _team_tree(code: str, dialect: str | None) -> exp.Expr | None:
    """The parsed code of a team model, or None when the check cannot read it."""
    plain = plain_code(code)
    return None if plain is None else _parsed(plain, dialect)


def _measures(tree: exp.Expr) -> frozenset[_Measure]:
    """Every aggregate of a column of one source or model in `tree`."""
    found: set[_Measure] = set()
    ctes = {
        cte.alias.casefold(): cte.this
        for cte in tree.find_all(exp.CTE)
        if isinstance(cte.this, exp.Select)
    }
    for select in tree.find_all(exp.Select):
        scope = _Scope(select, ctes)
        for agg in select.find_all(exp.AggFunc):
            if agg.find_ancestor(exp.Select) is not select:
                continue
            measure = scope.measure(agg)
            if measure is not None:
                found.add(measure)
    return frozenset(found)


def _table_name(table: exp.Table) -> str:
    parts = [p for p in (table.db, table.name) if p]
    return ".".join(parts).casefold()


class _Scope:
    """The tables one SELECT reads, by alias, and the CTEs it can see."""

    def __init__(self, select: exp.Select, ctes: dict[str, exp.Select]) -> None:
        self._tables: dict[str, exp.Table] = {}
        for table in _from_tables(select):
            self._tables[(table.alias or table.name).casefold()] = table
        self._ctes = ctes

    def measure(self, agg: exp.Expr) -> _Measure | None:
        func = next((name for kind, name in _AGGREGATES if type(agg) is kind), None)
        if func is None:
            return None
        arg = agg.this
        if isinstance(arg, exp.Distinct):
            if func != "count" or len(arg.expressions) != 1:
                return None
            func, arg = "count distinct", arg.expressions[0]
        if not isinstance(arg, exp.Column):
            return None
        resolved = self._resolve(arg)
        if resolved is None:
            return None
        table, column = resolved
        return (func, column, table)

    def _resolve(self, column: exp.Column) -> tuple[str, str] | None:
        """The (table, column) that `column` reads, or None."""
        name = column.name.casefold()
        qualifier = column.table.casefold()
        if qualifier:
            table = self._tables.get(qualifier)
        elif len(self._tables) == 1:
            (table,) = self._tables.values()
        else:
            return None
        if table is None:
            return None
        cte = self._ctes.get(table.name.casefold()) if not table.db else None
        if cte is None:
            return _table_name(table), name
        # One level through the CTE: its projection must be a plain column.
        inner = _Scope(cte, self._ctes)
        for projection in cte.expressions:
            if projection.alias_or_name.casefold() != name:
                continue
            source = projection.this if isinstance(projection, exp.Alias) else projection
            if not isinstance(source, exp.Column):
                return None
            inner_table = inner._tables.get(source.table.casefold()) if source.table else None
            if not source.table and len(inner._tables) == 1:
                (inner_table,) = inner._tables.values()
            if inner_table is None or inner_table.name.casefold() in inner._ctes:
                return None
            return _table_name(inner_table), source.name.casefold()
        return None


def _from_tables(select: exp.Select) -> list[exp.Table]:
    nodes: list[exp.Expr | None] = []
    from_ = select.args.get("from_")
    if from_ is not None:
        nodes.append(from_.this)
    nodes.extend(j.this for j in select.args.get("joins", ()))
    return [n for n in nodes if isinstance(n, exp.Table)]


def _describe(measure: _Measure) -> str:
    func, column, table = measure
    if func == "count distinct":
        return f"count(distinct {column}) from {table}"
    return f"{func}({column}) from {table}"


def unchecked_team_models(ctx: ProjectContext, dialect: str | None) -> tuple[str, ...]:
    """The names of the team models that `close_models` cannot read, sorted.

    A model is unchecked when its code holds Jinja other than ref and source,
    or when its code does not parse in `dialect`, the dialect of the script.
    """
    return tuple(
        sorted(m.name for m in ctx.existing_models if _team_tree(m.raw_code, dialect) is None)
    )


def close_models(change: ProjectChange, ctx: ProjectContext) -> tuple[CloseModel, ...]:
    """The team models that compute an aggregate of a column that a model here computes.

    In the order of `change.models`, then the team model name, then the
    measure. Empty when none match.
    """
    team: list[tuple[str, frozenset[_Measure]]] = []
    for info in sorted(ctx.existing_models, key=lambda m: m.name):
        tree = _team_tree(info.raw_code, change.dialect)
        if tree is not None:
            team.append((info.name, _measures(tree)))
    found: list[CloseModel] = []
    for model in change.models:
        own = _parsed(_own_sql(model.body), change.dialect)
        ours = frozenset() if own is None else _measures(own)
        for name, theirs in team:
            if name == model.name:
                continue
            found.extend(CloseModel(model.name, name, _describe(m)) for m in sorted(ours & theirs))
    return tuple(found)


def _own_sql(body: str) -> str:
    """A body of this change with ref and source as table names and its other Jinja neutral."""
    out = _SOURCE.sub(lambda m: f"{m['source']}.{m['table']}", body)
    out = _REF.sub(lambda m: m["name"], out)
    return _OWN_JINJA.sub("__jinja__", out)
