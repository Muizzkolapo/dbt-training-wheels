"""The join check: a CAUTION for each join of the pasted SQL that looks wrong. Pure.

Persona rounds after S4 (finding 8, R3, T1, U2, V1): in six rounds, five of
five personas saw the join `i.order_id = o.customer_id` fan out a `SUM`, and
the build passed with no warning. The check reads each SELECT of the pasted
SQL and records what it finds. It refuses nothing: the person's SQL can be
right, and only the person knows the data.

Two rules, each one CAUTION line:

1. Key name mismatch. An equality of a JOIN ON compares two key columns
   (`<x>_id` or `id`) with different names that name different things:
   `order_id` with `customer_id`. `id` with `<x>_id` is the same thing when
   `<x>` is the stem of the table of `id` (`customers.id = orders.customer_id`),
   by its alias, its name, or the table that a CTE of one table reads. A
   self-join on `id` (`staff.id = staff.manager_id`) is no note: `<x>` names
   a role there. Two stems where one ends with `_` and the other
   (`customer`, `dim_customer`) are the same thing.
2. Fan-out under an aggregate. `SUM`, `AVG` or `COUNT` of columns of one table
   A, in a SELECT that joins A to B, where the columns of B in the equalities
   of that join are not known to be unique in B. Known unique: a column that
   a team `unique` test checks (on a team model or on a declared source), the
   `GROUP BY` or `DISTINCT` columns of a CTE or of a table of the script
   (`propose_key`), a column of a `VALUES` list with no repeated value, and a
   unique column that a CTE of one table returns as it is. A column of a raw
   table that a team clean-up model returns as its tested key is unique too:
   `stg_shop__orders` returns `id as order_id`, and the team tests
   `order_id`, so `shop.orders.id` is unique.
   No note either when the join reads B by its key by name (`id`, or
   `<x>_id` where `<x>` names B) and the SELECT groups by that column: one
   total for each row of B (issue #102).

The check is conservative: no note when it cannot resolve a column to one
table, when it cannot tell what B is, when the ON condition is not a list of
equalities joined with AND, or when an aggregate reads columns of two tables.
`COUNT(*)`, `COUNT(DISTINCT ...)` and a window aggregate are no note: the
first counts rows on purpose, and the other two are not totals of A.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from dbtw.core import copy
from dbtw.core.assemble.close import plain_code
from dbtw.core.assemble.keys import KnownKeys, known_keys, propose_key, proposed_key
from dbtw.core.assemble.reuse import CAUTION
from dbtw.core.assemble.types import ProjectChange
from dbtw.core.context import ProjectContext
from dbtw.core.passes.types import Decision, ModelDraft

JOIN_KIND = "join_check"
JOIN_PREFIX = f"assemble.{JOIN_KIND}."

_KEY_NAME = re.compile(r"^(?:id|(?P<stem>.+)_id)$", re.IGNORECASE)

# The unique column sets of a table: each set has one row for each value.
# None: the tool cannot tell what the table is.
_Keys = tuple[frozenset[str], ...] | None


@dataclass(frozen=True, slots=True)
class TableKeys:
    """What the check knows of the tables that a SELECT can name.

    `raw`: the tested key columns of each declared raw table, by relation
    (`keys.known_keys`). `models`: the tested key columns of each team model,
    by name, case-folded. `drafts`: the key of each table that the script
    makes (`propose_key` of its SELECT), by bare name and by qualified name,
    case-folded. `seeds`: the names of the team seeds, case-folded.
    """

    raw: KnownKeys
    models: Mapping[str, tuple[str, ...]]
    drafts: Mapping[str, tuple[str, ...]]
    seeds: frozenset[str]


def table_keys(ctx: ProjectContext, drafts: Sequence[ModelDraft], dialect: str | None) -> TableKeys:
    """What the join check knows of the tables that the pasted SQL can name.

    The tested keys of the team's sources and models (with the source keys
    that a team clean-up model shows, `_clean_up_keys`), the key of each table
    that the script makes (`proposed_key`, the rule of the key card), and the
    team's seeds, whose keys are not known.
    """
    raw = {relation: list(columns) for relation, columns in known_keys(ctx).items()}
    for relation, column in _clean_up_keys(ctx, dialect):
        columns = raw.setdefault(relation, [])
        if column not in columns:
            columns.append(column)
    known: KnownKeys = {relation: tuple(columns) for relation, columns in raw.items()}
    models: dict[str, list[str]] = {}
    for model, column in ctx.model_keys:
        models.setdefault(model.casefold(), []).append(column)
    made: dict[str, tuple[str, ...]] = {}
    for draft in drafts:
        key = proposed_key(draft.unique_key, draft.body, dialect, known)
        made[draft.name.casefold()] = key
        made[draft.qualified_name.casefold()] = key
    return TableKeys(
        raw=known,
        models={name: tuple(columns) for name, columns in models.items()},
        drafts=made,
        seeds=frozenset(seed.casefold() for seed in ctx.existing_seeds),
    )


def _clean_up_keys(ctx: ProjectContext, dialect: str | None) -> list[tuple[tuple[str, str], str]]:
    """((schema, table), column) for each raw column that a team model returns as its tested key.

    Only a model that reads one source and no model, whose code is plain SQL
    with `source()` only (`plain_code`): one SELECT from the source, with no
    join, no GROUP BY and no DISTINCT. A filter keeps a column unique.
    """
    tested: dict[str, set[str]] = {}
    for model, column in ctx.model_keys:
        tested.setdefault(model, set()).add(column.casefold())
    relations = {
        (s.source_name, s.table): (s.schema.casefold(), s.identifier.casefold())
        for s in ctx.existing_sources
    }
    found: list[tuple[tuple[str, str], str]] = []
    for model in ctx.existing_models:
        keys = tested.get(model.name)
        if not keys or len(model.reads_sources) != 1 or model.reads_models:
            continue
        relation = relations.get(model.reads_sources[0])
        code = plain_code(model.raw_code)
        if relation is None or code is None:
            continue
        try:
            select = sqlglot.parse_one(code, read=dialect)
        except SqlglotError:
            continue
        if not isinstance(select, exp.Select) or any(
            select.args.get(part) for part in ("joins", "group", "distinct", "with_", "laterals")
        ):
            continue
        source = select.args.get("from_")
        if not isinstance(source, exp.From) or not isinstance(source.this, exp.Table):
            continue
        for projection in select.selects:
            column = projection.unalias()
            if isinstance(column, exp.Column) and projection.alias_or_name.casefold() in keys:
                found.append((relation, column.name))
    return found


def join_notes(change: ProjectChange, model: str) -> tuple[str, ...]:
    """The text of each join note of `model`, without the label "CAUTION:"."""
    return tuple(
        d.reason.removeprefix(f"{CAUTION} ")
        for d in change.decisions
        if d.key.startswith(JOIN_PREFIX) and d.model == model
    )


def join_records(draft: str, body: str, dialect: str | None, known: TableKeys) -> list[Decision]:
    """One tier-2 CAUTION record for each note of the SELECT `body` of the draft `draft`.

    Each record names the draft in `model`: `assembler._assigned_models` maps
    it to the final model name. A body that does not parse has no note.
    """
    return [
        Decision(
            key=f"{JOIN_PREFIX}{draft}.{index}",
            tier=2,
            action=f"join check of {draft}: {note}",
            reason=f"{CAUTION} {note}",
            plain_reason=f"{CAUTION} {note}",
            source_file="",
            line_start=0,
            line_end=0,
            model=draft,
        )
        for index, note in enumerate(check_joins(body, dialect, known))
    ]


def check_joins(body: str, dialect: str | None, known: TableKeys) -> tuple[str, ...]:
    """The note texts for the SQL `body`, once each, in the order of its SELECTs."""
    try:
        root = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return ()
    if not isinstance(root, exp.Query):
        return ()
    notes: list[str] = []
    try:
        for scope in traverse_scope(root):
            select = scope.expression
            if not isinstance(select, exp.Select) or not select.args.get("joins"):
                continue
            for note in _select_notes(scope, select, dialect, known):
                if note not in notes:
                    notes.append(note)
    except SqlglotError:
        # sqlglot cannot tell which table a name means (for example one alias
        # used twice in one FROM): the check cannot resolve the columns, so
        # the body has no note. A part of the notes would say that the rest
        # of the joins are right.
        return ()
    return tuple(notes)


@dataclass(frozen=True, slots=True)
class _Pair:
    """One equality of a JOIN ON between columns of two tables, by alias."""

    left: str
    left_column: str
    right: str
    right_column: str


@dataclass(frozen=True, slots=True)
class _Join:
    alias: str  # the table that the join adds
    pairs: tuple[_Pair, ...]  # the equalities of its ON that name the added table


def _select_notes(
    scope: Scope, select: exp.Select, dialect: str | None, known: TableKeys
) -> list[str]:
    aliases = list(scope.selected_sources)
    folded = {alias.casefold(): alias for alias in aliases}
    order = {alias: at for at, alias in enumerate(aliases)}
    joins: list[_Join] = []
    notes: list[str] = []
    for join in select.args.get("joins") or []:
        added = folded.get(join.alias_or_name.casefold())
        on = join.args.get("on")
        if added is None or on is None or join.args.get("kind") in ("SEMI", "ANTI"):
            continue
        pairs = _pairs(on, scope, folded)
        for pair in pairs:
            first, second = sorted(
                ((pair.left, pair.left_column), (pair.right, pair.right_column)),
                key=lambda side: order[side[0]],
            )
            if _mismatch(scope, first, second):
                notes.append(
                    copy.text(
                        "engine.join.key_mismatch",
                        a=first[0],
                        b=second[0],
                        a_column=f"{first[0]}.{first[1]}",
                        b_column=f"{second[0]}.{second[1]}",
                    )
                )
        named = tuple(p for p in pairs if added in (p.left, p.right))
        if named:
            joins.append(_Join(added, named))
    for aggregate, table in _aggregates(scope, select, folded):
        for other, columns in _joined_to(table, joins):
            if _grouped_own_key(scope, select, folded, other, columns):
                # One group for each row of B, by the key of B (issue #102).
                continue
            if not _unique(scope, other, columns, dialect, known):
                notes.append(
                    copy.text(
                        "engine.join.fan_out",
                        aggregate=aggregate.sql(dialect=dialect),
                        a=table,
                        b=other,
                    )
                )
    return notes


def _pairs(on: exp.Expr, scope: Scope, folded: Mapping[str, str]) -> tuple[_Pair, ...]:
    """The equalities of `on` between resolved columns of two tables.

    Only when `on` is equalities and other conditions joined with AND. An OR
    at the top gives none: the join can match on either side.
    """
    pairs: list[_Pair] = []
    for conjunct in _conjuncts(on):
        if not isinstance(conjunct, exp.EQ):
            continue
        left, right = conjunct.this, conjunct.expression
        if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
            continue
        left_alias = _resolve(left, scope, folded)
        right_alias = _resolve(right, scope, folded)
        if left_alias is None or right_alias is None or left_alias == right_alias:
            continue
        pairs.append(_Pair(left_alias, left.name, right_alias, right.name))
    return tuple(pairs)


def _conjuncts(node: exp.Expr) -> list[exp.Expr]:
    """The conditions that AND joins in `node`, at any depth of brackets."""
    node = node.unnest()
    if isinstance(node, exp.And):
        return [*_conjuncts(node.this), *_conjuncts(node.expression)]
    return [node]


def _resolve(column: exp.Column, scope: Scope, folded: Mapping[str, str]) -> str | None:
    """The alias of the table that `column` reads, or None when the tool cannot tell.

    A column with a table names its alias. A column with no table belongs to
    the one table of the SELECT, or to the one table whose columns the tool
    knows to hold it, when the tool knows the columns of every table.
    """
    if column.table:
        return folded.get(column.table.casefold())
    if len(folded) == 1:
        return next(iter(folded.values()))
    holders: list[str] = []
    for alias in folded.values():
        names = _output_names(scope.selected_sources[alias][1])
        if names is None:
            return None
        if column.name.casefold() in names:
            holders.append(alias)
    return holders[0] if len(holders) == 1 else None


def _output_names(source: object) -> frozenset[str] | None:
    """The case-folded column names of a CTE or a sub-query, or None when not known."""
    if not isinstance(source, Scope):
        return None
    expression = source.expression
    alias = expression.parent.args.get("alias") if expression.parent is not None else None
    if isinstance(alias, exp.TableAlias) and alias.columns:
        return frozenset(c.name.casefold() for c in alias.columns)
    if not isinstance(expression, exp.Select):
        return None
    names = [p.alias_or_name for p in expression.selects]
    if any(not name or name == "*" for name in names):
        return None
    return frozenset(name.casefold() for name in names)


def _mismatch(scope: Scope, first: tuple[str, str], second: tuple[str, str]) -> bool:
    """True when the two key columns name different things (rule 1)."""
    one, two = _KEY_NAME.match(first[1]), _KEY_NAME.match(second[1])
    if one is None or two is None or first[1].casefold() == second[1].casefold():
        return False
    stem_one, stem_two = one.group("stem"), two.group("stem")
    if stem_one is not None and stem_two is not None:
        a, b = stem_one.casefold(), stem_two.casefold()
        return not (a.endswith(f"_{b}") or b.endswith(f"_{a}"))
    # `id` against `<x>_id`: the same thing when `<x>` names the table of `id`.
    id_side, other_side, stem = (
        (first, second, stem_two) if stem_one is None else (second, first, stem_one)
    )
    assert stem is not None, "two `id` columns have the same name"
    id_names = _table_names(scope, id_side[0])
    other_tables = _table_names(scope, other_side[0]) - {other_side[0].casefold()}
    if id_names & other_tables:
        return False  # a self-join: `<x>` names a role, for example a manager
    return not any(_names_stem(name, stem.casefold()) for name in id_names)


def _table_names(scope: Scope, alias: str) -> set[str]:
    """The case-folded names of the table of `alias`: the alias, the name, and
    for a CTE of one table with no join, the names of that table."""
    names = {alias.casefold()}
    node, source = scope.selected_sources[alias]
    while True:
        if isinstance(node, exp.Table):
            names.add(node.name.casefold())
        if not isinstance(source, Scope):
            return names
        select = source.expression
        if not isinstance(select, exp.Select) or select.args.get("joins"):
            return names
        if len(source.selected_sources) != 1:
            return names
        node, source = next(iter(source.selected_sources.values()))


def _names_stem(name: str, stem: str) -> bool:
    """True when the table name `name` is `stem` or its plural, with or without a prefix."""
    forms = {stem, f"{stem}s", f"{stem}es"}
    if stem.endswith("y"):
        forms.add(f"{stem[:-1]}ies")
    return any(name == form or name.endswith(f"_{form}") for form in forms)


def _aggregates(
    scope: Scope, select: exp.Select, folded: Mapping[str, str]
) -> list[tuple[exp.Expr, str]]:
    """Each SUM, AVG and COUNT of `select` with the one table that its columns read."""
    found: list[tuple[exp.Expr, str]] = []
    for projection in select.selects:
        for node in projection.find_all(exp.Sum, exp.Avg, exp.Count):
            if node.find_ancestor(exp.Select) is not select or isinstance(node.parent, exp.Window):
                continue
            argument = node.this
            if not isinstance(argument, exp.Expr) or isinstance(argument, exp.Star | exp.Distinct):
                continue
            columns = list(argument.find_all(exp.Column))
            if not columns:
                continue
            tables = {_resolve(column, scope, folded) for column in columns}
            if len(tables) != 1 or None in tables:
                continue
            (table,) = tables
            assert table is not None
            found.append((node, table))
    return found


def _grouped_own_key(
    scope: Scope,
    select: exp.Select,
    folded: Mapping[str, str],
    alias: str,
    columns: frozenset[str],
) -> bool:
    """True when the join reads the table `alias` by its own key, and `select` groups by it.

    `SELECT c.id, COUNT(o.id) FROM customers c LEFT JOIN orders o ON
    o.customer_id = c.id GROUP BY c.id` counts the orders of each customer.
    `id` of customers is the key of customers by its name, and the GROUP BY
    holds it: one count for each customer. A key by name is `id`, or
    `<x>_id` where `<x>` names the table (`customers.customer_id`). A join
    on another column, such as `orders.customer_id`, keeps the note: many
    orders have one customer_id (the persona rounds after S4).
    """
    if len(columns) != 1:
        return False
    (column,) = columns
    named = _KEY_NAME.match(column)
    if named is None:
        return False
    stem = named.group("stem")
    if stem is not None and not any(
        _names_stem(name, stem.casefold()) for name in _table_names(scope, alias)
    ):
        return False
    group = select.args.get("group")
    if not isinstance(group, exp.Group):
        return False
    return any(
        isinstance(item, exp.Column)
        and item.name.casefold() == column
        and _resolve(item, scope, folded) == alias
        for item in group.expressions
    )


def _joined_to(table: str, joins: Sequence[_Join]) -> list[tuple[str, frozenset[str]]]:
    """Each table that a join links straight to `table`, with its columns in that join.

    When `table` is the table that the join adds, the other side is the one
    earlier table of its equalities (none when they name two). Else the
    other side is the added table, with each of its columns in the equalities.
    """
    found: list[tuple[str, frozenset[str]]] = []
    for join in joins:
        if join.alias == table:
            others = {p.left if p.right == table else p.right for p in join.pairs}
            if len(others) != 1:
                continue
            (other,) = others
            columns = {p.left_column if p.left == other else p.right_column for p in join.pairs}
        else:
            if not any(table in (p.left, p.right) for p in join.pairs):
                continue
            other = join.alias
            columns = {p.left_column if p.left == other else p.right_column for p in join.pairs}
        found.append((other, frozenset(c.casefold() for c in columns)))
    return found


def _unique(
    scope: Scope, alias: str, columns: frozenset[str], dialect: str | None, known: TableKeys
) -> bool:
    """True when `columns` of the table `alias` are known to be unique, or when
    the tool cannot tell what the table is (no note then)."""
    node, source = scope.selected_sources[alias]
    keys = _keys_of(node, source, dialect, known)
    if keys is None:
        return True
    return any(key <= columns for key in keys)


def _keys_of(node: exp.Expr, source: object, dialect: str | None, known: TableKeys) -> _Keys:
    if isinstance(source, Scope):
        return _scope_keys(source, dialect, known)
    if not isinstance(node, exp.Table):
        return None
    name = node.name.casefold()
    if node.db:
        qualified = ".".join(p for p in (node.catalog, node.db, node.name) if p).casefold()
        if qualified in known.drafts:
            return _set_of(known.drafts[qualified])
        return tuple(
            frozenset({c.casefold()}) for c in known.raw.get((node.db.casefold(), name), ())
        )
    if name in known.drafts:
        return _set_of(known.drafts[name])
    if name in known.models:
        return tuple(frozenset({c.casefold()}) for c in known.models[name])
    if name in known.seeds:
        return ()
    return None


def _set_of(key: tuple[str, ...]) -> tuple[frozenset[str], ...]:
    return (frozenset(c.casefold() for c in key),) if key else ()


def _scope_keys(scope: Scope, dialect: str | None, known: TableKeys) -> _Keys:
    """The unique column sets of a CTE or a sub-query, by its output names."""
    expression = scope.expression
    cte = expression.parent
    if isinstance(cte, exp.CTE):
        values = _values_keys(cte)
        if values is not None:
            return values
    if not isinstance(expression, exp.Select):
        return ()
    grain = propose_key(expression, dialect, {})
    if grain:
        return _set_of(grain)
    if expression.args.get("group") or expression.args.get("distinct"):
        return ()
    if expression.args.get("joins") or len(scope.selected_sources) != 1:
        return ()
    node, source = next(iter(scope.selected_sources.values()))
    inner = _keys_of(node, source, dialect, known)
    if not inner:
        return ()
    # A column of the table that the SELECT returns as it is, by its output name.
    returned: dict[str, str] = {}
    for projection in expression.selects:
        if isinstance(projection, exp.Star):
            return inner
        column = projection.unalias()
        if isinstance(column, exp.Column) and projection.alias_or_name:
            returned.setdefault(column.name.casefold(), projection.alias_or_name.casefold())
    kept = [frozenset(returned[c] for c in key) for key in inner if all(c in returned for c in key)]
    return tuple(kept)


def _values_keys(cte: exp.CTE) -> tuple[frozenset[str], ...] | None:
    """The columns of a `VALUES` CTE with no repeated value and no NULL, or None
    when the CTE is not a `VALUES` list with column names."""
    select = cte.this
    if not isinstance(select, exp.Select) or select.args.get("where"):
        return None
    source = select.args.get("from_")
    values = source.this if isinstance(source, exp.From) else None
    if not isinstance(values, exp.Values):
        return None
    cte_alias = cte.args.get("alias")
    values_alias = values.args.get("alias")
    columns = (cte_alias.columns if cte_alias is not None else []) or (
        values_alias.columns if values_alias is not None else []
    )
    rows = values.expressions
    if not columns or not all(
        isinstance(row, exp.Tuple) and len(row.expressions) == len(columns) for row in rows
    ):
        return None
    keys: list[frozenset[str]] = []
    for index, column in enumerate(columns):
        cells = [row.expressions[index] for row in rows]
        if not all(isinstance(cell, exp.Literal) for cell in cells):
            continue
        texts = [cell.sql() for cell in cells]
        if len(set(texts)) == len(texts):
            keys.append(frozenset({column.name.casefold()}))
    return tuple(keys)
