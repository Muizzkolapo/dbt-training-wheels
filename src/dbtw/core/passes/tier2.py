"""Tier-2 (decision-requiring) passes: conversions where the SQL alone
doesn't settle dbt's answer, so each conversion carries a design Decision
(or, when the SQL can't be mapped at all, a Decision explaining the refusal).

Like tier 1, each pass is a pure function PassState -> PassState. Consumed
statements always leave a Decision; refusals this pass is responsible for
(not simply "not this pass's statement shape") leave one too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp

from dbtw.core.ingest.types import ClassifiedStatement
from dbtw.core.naming import compare_targets, qualified_name, same_identifier, target_key
from dbtw.core.passes.collisions import replace_draft, written_earlier
from dbtw.core.passes.tier1 import handover_key
from dbtw.core.passes.types import (
    Decision,
    ModelDraft,
    Option,
    PassState,
    Subject,
    Tier,
    append_option,
    merge_option,
    unique_key_config,
    verify_option,
)
from dbtw.core.projections import known_projections

# The name of every caveat `_merge_caveats` records. Each one describes what
# dbt's merge strategy does, so each one is true only of a model that still
# merges. An answer or a materialization choice in `assemble` can leave the
# model as something else, and `assemble` then removes these caveats. It finds
# them by this list, so a new caveat name goes here too.
# The name of every Decision here that records the materialization of the
# draft it creates. See `tier1.DRAFT_MATERIALIZATION_RECORDS`, which is the
# same list for tier 1.
DRAFT_MATERIALIZATION_RECORDS = ("truncate_insert_columns",)

MERGE_CAVEATS = (
    "merge.no_insert_branch",
    "merge.no_update_branch",
    "merge.update_columns",
    "merge.insert_columns",
    "merge.assigned_values",
    "merge.branch_condition",
)


def _projected_columns(body: str, dialect: str | None) -> tuple[str, ...]:
    """The output column names a model body projects, for `Subject.candidates`
    -- or empty when they are not all knowable.

    Takes the body rather than the draft it came off because the body is all
    it reads, and a signature that asked for the whole draft would suggest
    otherwise.

    Both flags `known_projections` returns mean the same thing here, so both
    collapse to the same answer: the list of names is not the whole output
    row, and offering a partial list as the choices would name some of the
    user's columns while silently omitting the rest -- a dropdown that has
    invented the shape of their table. Empty is read as "none known" (see
    `Subject`), so the consumer falls back to free text and every column
    stays reachable; a partial list makes the ones it left out invisible.

    None -- a body that did not parse as a query -- is a third unknown and
    is kept apart from the star case in `known_projections` for that reason,
    but a picker has only the two answers to give, so it lands on the same
    empty one. An append draft's body is always the INSERT's own SELECT
    rendered and re-parsed with a single dialect, so this branch is not
    reachable from the pass; it is here because folding None into a claim
    about the query would be the guess `known_projections` warns against.
    """
    parsed = known_projections(body, dialect)
    if parsed is None:
        return ()
    names, has_star, has_unnamed = parsed
    if has_star or has_unnamed:
        return ()
    return tuple(name for name, _quoted in names)


def _parse(stmt: ClassifiedStatement, dialect: str | None) -> exp.Expr:
    return sqlglot.parse_one(stmt.raw.text, read=dialect)


def _as_table(obj: object) -> exp.Table | None:
    if isinstance(obj, exp.Table):
        return obj
    if isinstance(obj, exp.Schema) and isinstance(obj.this, exp.Table):
        return obj.this
    return None


def _target_of(node: exp.Expr) -> exp.Table | None:
    if isinstance(node, exp.Insert):
        return _as_table(node.this)
    if isinstance(node, exp.TruncateTable):
        return _as_table(node.expressions[0]) if node.expressions else None
    if isinstance(node, exp.Delete):
        return _as_table(node.this)
    if isinstance(node, exp.Merge):
        # A MERGE writes its target as surely as an INSERT does. Leaving it
        # out here made a pending MERGE invisible to `_pending_writers`, so a
        # pending INSERT blocked a later MERGE but never the reverse.
        return _as_table(node.this)
    return None


def _decision(
    stmt: ClassifiedStatement,
    index: int,
    name: str,
    tier: Tier,
    action: str,
    reason: str,
    question: str = "",
    plain_question: str = "",
    chosen: str = "",
    options: tuple[Option, ...] = (),
    subject: Subject | None = None,
) -> Decision:
    return Decision(
        key=f"tier2.{name}.{stmt.raw.source_file}:{index}",
        tier=tier,
        action=action,
        reason=reason,
        source_file=stmt.raw.source_file,
        line_start=stmt.raw.line_start,
        line_end=stmt.raw.line_end,
        question=question,
        plain_question=plain_question,
        chosen=chosen,
        options=options,
        subject=subject,
    )


def _collision_decision(
    stmt: ClassifiedStatement,
    index: int,
    pass_name: str,
    tier: Tier,
    table_name: str,
    draft: ModelDraft,
    verdict: str,
    existing: ModelDraft,
) -> Decision:
    """Turn a `collisions.replace_draft` verdict into the Decision it implies.

    Mirrors tier 1's wording for the same three verdicts (`superseded`,
    `redefinition`, `collision`) so a model's collision history reads the
    same regardless of which tier resolved it -- see `collisions.py` for why
    every drafting pass, tier 1 and tier 2 alike, must route through
    `replace_draft` rather than appending a draft directly.
    """
    if verdict == "superseded":
        return _decision(
            stmt,
            index,
            f"{pass_name}.supersede",
            tier,
            action=(
                f"superseded: a later definition replaces this earlier definition of {table_name}"
            ),
            reason=(
                "a later statement in the SQL that the tool reads defines this model. dbt keeps "
                "only the final definition"
            ),
        )
    if verdict == "redefinition":
        return _decision(
            stmt,
            index,
            f"{pass_name}.redefinition",
            tier,
            action=f"redefinition of {table_name}: kept the last definition",
            reason=(
                "the SQL that the tool reads has two definitions of this table. "
                "A dbt model is one file, "
                "so the last definition wins"
            ),
        )
    return _decision(
        stmt,
        index,
        f"{pass_name}.collision",
        tier,
        action=(
            f"{existing.qualified_name} and {draft.qualified_name} both map to "
            f"model {table_name}: kept {draft.qualified_name}. Resolve the "
            "collision before you deploy"
        ),
        reason=(
            "two different source tables produce the same model name. dbt needs "
            "one definition for each model"
        ),
    )


def _pending_writers(
    pending: list[tuple[int, ClassifiedStatement]], dialect: str | None
) -> list[tuple[int, tuple[str, str, str]]]:
    """`(index, identity)` for every pending statement that would build a
    model for a target, for `collisions.written_earlier`.

    The kinds listed are those that can become a model of their own. Not all
    of them will — a column-list INSERT with no TRUNCATE before it is
    refused, not modelled — but each still writes the table when the script
    runs, which is the question `written_earlier` asks. A bare `TRUNCATE` is
    not listed: it pairs with an INSERT or is dropped, and `append_pass`
    checks for one separately with the tri-state its own DELETE check uses.
    """
    writers: list[tuple[int, tuple[str, str, str]]] = []
    for index, stmt in pending:
        if stmt.kind not in ("insert_select", "merge", "create_table_as"):
            continue
        table = _target_of(_parse(stmt, dialect))
        if table is not None:
            writers.append((index, target_key(table)))
    return writers


def truncate_insert_columns_pass(state: PassState) -> PassState:
    """Pair a pending TRUNCATE with a later column-list INSERT on the same
    target, mapping the INSERT's column list positionally onto its SELECT.

    This is the pairing tier 1's `truncate_insert_pass` deliberately refuses:
    an INSERT with an explicit column list (`node.this` is `exp.Schema`). An
    INSERT with no column list isn't this pass's concern at all — it's
    skipped exactly like a statement of the wrong kind, no Decision, because
    tier 1 already owns that pairing.

    A truncate is looked up by (source_file, qualified_name) — never by bare
    name, so two same-named tables in different schemas or catalogs can
    never cross-pair. Once a later matching INSERT is found, the truncate's
    lookup entry is deleted immediately, in the one place a match is made,
    *before* branching into "pairs cleanly" / "column count mismatch" /
    "star projection" outcomes. That single, unconditional deletion is what
    keeps slice 3's stale-entry bug from recurring: there is exactly one
    code path that can claim a truncate, so a second INSERT on the same
    target — however this first one is resolved — can never silently
    re-pair with an already-claimed truncate and discard prior work.
    """
    pending = list(state.pending)
    drafts = state.drafts
    decisions = list(state.decisions)
    consumed: set[int] = set()
    writers = _pending_writers(pending, state.dialect)
    # Keyed by naming.target_key like tier 1's own pairing, not by the
    # target's raw spelling: tier 1 hands this pass a pair it already found
    # and told the report it was leaving here, so failing to re-find it
    # strands both statements under a promise the report has made.
    truncates: dict[tuple[str, tuple[str, str, str]], tuple[int, ClassifiedStatement]] = {}
    for index, stmt in pending:
        if stmt.kind == "truncate":
            node = _parse(stmt, state.dialect)
            table = _target_of(node)
            if table is not None:
                key = (stmt.raw.source_file, target_key(table))
                truncates[key] = (index, stmt)
            continue
        if stmt.kind != "insert_select":
            continue
        node = _parse(stmt, state.dialect)
        if not isinstance(node.this, exp.Schema):
            continue  # no column list: tier 1's bare pair, not this pass's concern
        table = _target_of(node)
        if table is None:
            continue
        key = (stmt.raw.source_file, target_key(table))
        pair = truncates.get(key)
        if pair is None or pair[0] > index:
            # No truncate before this INSERT to pair with, for one of two
            # reasons, and it owes a Decision either way: this pass owns
            # INSERTs with a column list, so declining one is a refusal it is
            # responsible for, not a statement shape it may pass over. Both
            # were silent before — a lone column-list INSERT was read,
            # converted by nobody (`append_pass` skips any INSERT carrying a
            # column list) and never mentioned in the report at all.
            if written_earlier(drafts, writers, target_key(table), index):
                decisions.append(
                    _decision(
                        stmt,
                        index,
                        "truncate_insert_columns",
                        2,
                        action=(
                            f"deferred: INSERT INTO {table.name} is one of several statements that "
                            f"write {table.name} in the SQL that the tool reads. Together they "
                            "are one multi-statement build (catalog 2.8, deferred to "
                            "slice 6c)"
                        ),
                        reason=(
                            "an earlier statement in the SQL that the tool reads also writes this "
                            "target. Both statements run, and both leave rows in the "
                            "target. A dbt model is one SELECT. As a model, this "
                            "statement would replace what the other statement produces, "
                            "or claim to be the whole of a target that two statements "
                            "write. A combination of the two would be a query that the "
                            "script never wrote"
                        ),
                    )
                )
            else:
                decisions.append(
                    _decision(
                        stmt,
                        index,
                        "truncate_insert_columns",
                        2,
                        action=(
                            f"deferred: INSERT INTO {table.name} has an explicit column "
                            "list but no TRUNCATE before it to pair with"
                        ),
                        reason=(
                            "in a TRUNCATE+INSERT rebuild, the pair defines all the "
                            "contents of the table. There, a column list maps positionally "
                            "onto the projections of the SELECT. Alone, this INSERT appends "
                            "rows under a column mapping. This tool does not make that "
                            "change yet (catalog 2.8). So the tool leaves the "
                            "statement as written, and does not change it into an append "
                            "that drops the mapping"
                        ),
                    )
                )
            continue
        # This is the only place a truncate is matched against a candidate
        # INSERT. Removing it here, before any branch below, means a truncate
        # can be claimed at most once — see the docstring.
        del truncates[key]
        # Claimed, so tier 1's handover note is a promise kept. Every branch
        # below records this pass's own Decision about the pair -- converted,
        # or refused with the reason -- so leaving the note would show the
        # reader "deferred ... left for that pass" beside what that pass did.
        handover = handover_key(stmt.raw.source_file, index)
        decisions = [d for d in decisions if d.key != handover]
        columns = node.this.expressions
        select = node.expression
        projections = select.expressions if isinstance(select, exp.Select) else []
        if any(projection.is_star for projection in projections):
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "truncate_insert_columns",
                    2,
                    action=(
                        f"deferred: INSERT INTO {table.name} selects * against an explicit "
                        "column list, so the tool cannot map the columns positionally"
                    ),
                    reason=(
                        "a star projection hides the number of columns. So the tool "
                        "cannot map the column list onto the projection positionally"
                    ),
                )
            )
            continue
        if len(projections) != len(columns):
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "truncate_insert_columns",
                    2,
                    action=(
                        f"deferred: the column count of INSERT INTO {table.name} does not "
                        "match the projection count of its SELECT"
                    ),
                    reason=(
                        "a positional column mapping needs the same number of items on both "
                        "sides: columns in the list and projections in the SELECT"
                    ),
                )
            )
            continue
        aliased_select = select.copy()
        aliased_select.set(
            "expressions",
            [
                exp.alias_(projection.copy(), column.name)
                for projection, column in zip(projections, columns, strict=True)
            ],
        )
        body = aliased_select.sql(dialect=state.dialect, pretty=True)
        draft = ModelDraft(
            name=table.name,
            qualified_name=qualified_name(table),
            identity=target_key(table),
            body=body,
            materialization="table",
            grants=(),
            source_indices=(pair[0], index),
            leading_comments=tuple(c.strip() for c in (node.comments or ())),
        )
        drafts, verdict, existing = replace_draft(drafts, draft)
        consumed.update({pair[0], index})
        if verdict is not None:
            assert existing is not None  # every non-None verdict has a prior draft
            decisions.append(
                _collision_decision(
                    stmt, index, "truncate_insert_columns", 1, table.name, draft, verdict, existing
                )
            )
        if verdict == "superseded":
            continue
        decisions.append(
            _decision(
                stmt,
                index,
                "truncate_insert_columns",
                1,
                action=(
                    f"The TRUNCATE and the INSERT INTO {table.name} become one model "
                    "with materialized='table'. The names of the column list become the "
                    "aliases of the SELECT columns, in order."
                ),
                reason=(
                    "A TRUNCATE before an INSERT is a full rebuild, the same as "
                    "materialized='table' in dbt. The tool maps the column list to the "
                    "columns of the SELECT by position."
                ),
            )
        )
    return PassState(
        pending=tuple((i, s) for i, s in pending if i not in consumed),
        drafts=drafts,
        decisions=tuple(decisions),
        dialect=state.dialect,
    )


def _target_alias(table: exp.Table) -> tuple[str, bool]:
    """The name a MERGE's own clauses qualify the target by — its alias when
    it has one, its bare name otherwise — and whether that was written quoted,
    so it can be compared with `naming.same_identifier` like any other
    identifier rather than as raw text.
    """
    alias_node = table.args.get("alias")
    identifier = alias_node.this if isinstance(alias_node, exp.TableAlias) else table.this
    text = table.alias if isinstance(alias_node, exp.TableAlias) else table.name
    return text, bool(isinstance(identifier, exp.Identifier) and identifier.quoted)


def _qualifier(column: exp.Column) -> tuple[str, bool]:
    """A column's table qualifier and whether it was written quoted; `("",
    False)` when the column is unqualified.
    """
    node = column.args.get("table")
    return column.table, bool(isinstance(node, exp.Identifier) and node.quoted)


def _qualifies_to(column: exp.Column, target: tuple[str, bool]) -> bool:
    """Whether `column` is qualified to `target`, by `same_identifier`."""
    text, quoted = _qualifier(column)
    name, name_quoted = target
    return bool(text) and same_identifier(text, quoted, name, name_quoted)


def _merge_unique_key(
    node: exp.Merge, target: tuple[str, bool]
) -> tuple[tuple[str, ...], str | None]:
    """Target-side column names from the ON clause; `(keys, refusal_reason)`.

    `refusal_reason` is `None` iff `keys` is non-empty; otherwise it names why
    no key could be extracted, for `merge_pass` to turn into a Decision:

    - `"disjunctive"`: the ON clause contains an `exp.Or` anywhere — dbt's
      `unique_key` is inherently a conjunction of columns, so a disjunctive
      match condition (`t.id = s.id OR t.legacy_id = s.legacy_id`) has no
      `unique_key` representation. Detected before any equality is walked,
      so an OR anywhere in the clause refuses the whole clause rather than
      silently keying on whichever equalities happen not to sit under it.
    - `"no_key"`: walking `find_all(exp.EQ)` (which descends through `And`
      transparently, so `t.id = s.id` and `t.a = s.a AND t.b = s.b` both
      yield their keys) found no usable equality. An equality is usable only
      when both sides are `exp.Column` (`ON 1 = 1` has neither) AND exactly
      one side's table qualifier matches `target` (the MERGE target's alias,
      or its bare name when unaliased — see `_target_alias`), compared with
      `naming.same_identifier` so `ON T.id = s.id` against `AS t` still keys
      on the target — `s.src_id = t.id` keys on `id`, not
      `src_id`, because `unique_key` must name a column on the target model,
      never the source. An equality qualified to neither side of the target
      (`other.x = elsewhere.y`) or ambiguously to both is excluded, same as
      one with a non-Column side. A target column equated twice (`t.id =
      s.id AND t.id = s.id2`) dedupes to one entry, in the order the
      equalities were written.
    """
    on = node.args["on"]
    if next(on.find_all(exp.Or), None) is not None:
        return (), "disjunctive"
    keys: list[str] = []
    for key_column, _other in _key_equalities(node, target):
        if key_column.name not in keys:
            keys.append(key_column.name)
    if not keys:
        return (), "no_key"
    return tuple(keys), None


def _key_equalities(
    node: exp.Merge, target: tuple[str, bool]
) -> list[tuple[exp.Column, exp.Column]]:
    """Each usable ON-clause equality as `(target side, other side)`, in the
    order written — see `_merge_unique_key` for which equalities are usable.

    The other side is what the key column is matched against, so it is also
    the value a row inserted for that key carries: `_merge_projection` reads
    it as the key column's source.
    """
    pairs: list[tuple[exp.Column, exp.Column]] = []
    for eq in node.args["on"].find_all(exp.EQ):
        if not (isinstance(eq.this, exp.Column) and isinstance(eq.expression, exp.Column)):
            continue
        this_is_target = _qualifies_to(eq.this, target)
        expression_is_target = _qualifies_to(eq.expression, target)
        if this_is_target and not expression_is_target:
            pairs.append((eq.this, eq.expression))
        elif expression_is_target and not this_is_target:
            pairs.append((eq.expression, eq.this))
        # else ambiguous: neither side (or both sides) qualify to the target
    return pairs


@dataclass(frozen=True, slots=True)
class _MergeBranches:
    """What a MERGE's WHEN branches actually do — see `_merge_branches`."""

    unsupported: tuple[str, ...]  # branches dbt's merge cannot perform, verbatim
    unreadable: tuple[str, ...]  # branches assigning something other than a column, verbatim
    unpairable: tuple[str, ...]  # branches whose columns and values differ in count, verbatim
    no_source_values: tuple[str, ...]  # branches writing nothing from the source, verbatim
    valueless_inserts: int  # INSERT branches naming columns but supplying no values
    updates_matched: bool  # any WHEN MATCHED THEN UPDATE branch at all
    inserts_unmatched: bool  # any WHEN NOT MATCHED THEN INSERT branch at all
    restricted_updates: int  # of those, how many named particular columns
    restricted_inserts: int  # of those, how many named particular columns
    updated_columns: tuple[str, ...]  # named UPDATE SET targets; () means "all"
    inserted_columns: tuple[str, ...]  # named INSERT target columns; () means "all"
    rewritten: tuple[tuple[str, str], ...]  # (column, value) not from a same-named source column
    conditions: tuple[str, ...]  # per-branch conditions dbt's merge has no place for
    unnamed: tuple[str, ...]  # converted branches writing columns they do not name, verbatim
    assignments: tuple[tuple[tuple[str, bool], exp.Expr], ...]  # every (column, value) written
    update_sets: tuple[tuple[tuple[str, bool], ...], ...]  # columns each matched branch names
    insert_sets: tuple[tuple[tuple[str, bool], ...], ...]  # columns each unmatched branch names


def _named_columns(node: exp.Expr) -> list[tuple[str, bool]] | None:
    """The particular columns a branch target names, each with whether it was
    written quoted; `[]` when it names none, or `None` when it names them in a
    shape that is not a column at all.

    `[]` and `None` are different answers to different questions. `[]` says
    the target restricts nothing — every column, which is what dbt's merge
    does anyway and so needs no caveat. `None` says the target is not a
    column, so there is no restriction to report and no conversion to make;
    `_merge_branches` refuses the branch rather than guess which column it
    meant.

    The shapes, probed on sqlglot 30.18.0:

    - `exp.Star` — a bare `*`, as in `UPDATE SET *` and `INSERT *`: every
      column.
    - `exp.Column` — `t.n`, bare `n`, `t.a.b`, and each member of a Tuple. A
      `t.*` is a Column wrapping a Star, so it means every column too.
    - `exp.Tuple` — an INSERT list's `(id, city)`, and the target of a
      row-value assignment `SET (city, email) = (s.city, s.email)`, which is
      the standard's spelling of `SET city = s.city, email = s.email` and
      restricts the update to exactly the same columns.
    - `exp.Paren` — a row value naming exactly one column, `SET (city) =
      (s.city)`, which sqlglot does not make a one-member Tuple of. Same
      restriction, one bracket shallower.
    - anything else — `SET t.data['city'] = s.city` puts a `Bracket` here,
      assigning one path inside a column rather than the column. dbt's merge
      assigns whole columns only, so there is nothing to convert it into.
    """
    if isinstance(node, exp.Star):
        return []
    if isinstance(node, exp.Paren):
        return _named_columns(node.this)
    if isinstance(node, exp.Tuple):
        columns: list[tuple[str, bool]] = []
        for member in node.expressions:
            named = _named_columns(member)
            if named is None:
                return None
            columns.extend(named)
        return columns
    if not isinstance(node, exp.Column):
        return None
    identifier = node.this
    if isinstance(identifier, exp.Star):
        return []
    return [(node.name, bool(isinstance(identifier, exp.Identifier) and identifier.quoted))]


def _insert_without_values(then: exp.Insert) -> bool:
    """Whether an INSERT branch names target columns but supplies nothing to
    put in them, which is not a restriction to those columns at all.

    `INSERT DEFAULT VALUES` writes a row of the target's own column defaults
    and reads nothing from the source. sqlglot parses it into a target column
    list holding the DEFAULT keyword rather than a shape of its own (probed on
    30.18.0), so it arrives looking exactly like `INSERT (DEFAULT)` — read as
    a column list it would invent a column named DEFAULT that no target has.
    sqlglot also accepts `INSERT (id, city)` with no VALUES clause, which no
    warehouse would run; both are a column list with nothing to fill it.

    `INSERT *`, `INSERT VALUES (...)` and Snowflake's `INSERT ROW` each leave
    something other than a Tuple in `this` (probed), so none of them reach
    here and none is refused for it.
    """
    return isinstance(then.this, exp.Tuple) and not then.args.get("expression")


@dataclass(frozen=True, slots=True)
class _BranchWrite:
    """What one convertible WHEN branch writes — see `_branch_write`."""

    columns: tuple[tuple[str, bool], ...]  # named targets; () means "every column"
    rewritten: tuple[tuple[str, str], ...]  # (column, value SQL) not from a same-named column
    reads_source: bool  # any value at all taken from the source row
    pairs: tuple[tuple[tuple[str, bool], exp.Expr], ...]  # each named column with its value
    unnamed: bool  # writes columns it does not name: `INSERT *`, `SET *`, positional VALUES


def _members(node: exp.Expr | None) -> list[exp.Expr] | None:
    """The members of a row value, or `None` if `node` is not one.

    A row value of several columns is a `Tuple` and one of a single column a
    `Paren` (probed on 30.18.0), on both sides of a row-value assignment and
    in an INSERT's column list and VALUES alike.
    """
    if isinstance(node, exp.Tuple):
        return list(node.expressions)
    if isinstance(node, exp.Paren):
        return [node.this]
    return None


def _from_source(target: tuple[str, bool], value: exp.Expr, target_alias: tuple[str, bool]) -> bool:
    """Whether dbt's merge would write `target` with the same value this
    assignment does, when the model body is the USING source unchanged.

    dbt fills every column of an inserted or updated row from the model's own
    SELECT. When that SELECT is the USING source as it stands (`SELECT *`, or
    a subquery as written), the only assignment dbt reproduces is one taking
    the source's column of the same name. A constant, a `DEFAULT`, an
    expression, a differently named column, or the target's own column is
    something dbt will replace.

    This is not the whole answer when `_merge_projection` narrows the body:
    the projection aliases a differently named source column to its target
    (`s.name AS full_name`), so dbt then reproduces that assignment too.
    `_merge_caveats` reads the pairs this flags only when no projection was
    derived.

    A column qualified to nothing is read as the source's: an unqualified
    right-hand side naming the target's column would be a self-assignment, so
    the source is the only reading under which the statement does anything.
    """
    if not isinstance(value, exp.Column) or isinstance(value.this, exp.Star):
        return False
    if _qualifies_to(value, target_alias):
        return False
    name, quoted = target
    identifier = value.this
    value_quoted = bool(isinstance(identifier, exp.Identifier) and identifier.quoted)
    return same_identifier(name, quoted, value.name, value_quoted)


def _pair(
    targets: list[tuple[str, bool]],
    values: list[exp.Expr],
    target_alias: tuple[str, bool],
    dialect: str | None,
) -> list[tuple[str, str]] | None:
    """The named columns whose value dbt will not reproduce from an unnarrowed
    body (see `_from_source`), paired with the value the script wrote, or
    `None` when the two lists cannot be lined up.

    A column list and a VALUES list of different lengths (`INSERT (id, city)
    VALUES (s.id)`) says nothing about which column gets which value, so it is
    not half-read — the caller refuses the branch.
    """
    if len(targets) != len(values):
        return None
    return [
        (name, value.sql(dialect=dialect))
        for (name, quoted), value in zip(targets, values, strict=True)
        if not _from_source((name, quoted), value, target_alias)
    ]


def _branch_write(
    then: exp.Update | exp.Insert, target_alias: tuple[str, bool], dialect: str | None
) -> _BranchWrite | Literal["unreadable", "unpairable"]:
    """What a branch writes and where each value comes from, or which of the
    two ways it could not be read: `"unreadable"` for a target that is not a
    column (see `_named_columns`), `"unpairable"` for a column list its values
    do not line up with. The two refuse for different reasons, so they are
    told apart here rather than collapsed into one.

    Reading only the target columns and not the values would call `INSERT
    (id, city) VALUES (s.id, DEFAULT)` a restriction to id and city and stop
    there, saying nothing about dbt filling city from the model's SELECT
    instead of leaving the target's default in it.
    """
    if isinstance(then, exp.Insert):
        target = then.this
        # `INSERT *` and Snowflake's `INSERT ROW` write every source column
        # and name none (probed on 30.18.0), so they are exactly what dbt's
        # merge does and there is nothing to pair or report.
        if isinstance(target, (exp.Star, exp.Var)):
            return _BranchWrite(columns=(), rewritten=(), reads_source=True, pairs=(), unnamed=True)
        # `INSERT VALUES ...` leaves `this` None; `INSERT (id, city) VALUES
        # ...` writes a Tuple of columns, which `_named_columns` reads.
        if target is None:
            columns = []
        else:
            named = _named_columns(target)
            if named is None:
                return "unreadable"
            columns = named
        values = _members(then.args.get("expression")) or []
        # A positional INSERT names no column to attach a value to, so only
        # whether the values read the source at all can be said of it.
        rewritten = _pair(columns, values, target_alias, dialect) if columns and values else []
        if rewritten is None:
            return "unpairable"
        return _BranchWrite(
            columns=tuple(columns),
            rewritten=tuple(rewritten),
            reads_source=any(_reads_source(value, target_alias) for value in values),
            # `_pair` returned a list, so the two lists are of equal length.
            pairs=tuple(zip(columns, values, strict=True)) if columns else (),
            unnamed=not columns,
        )
    columns = []
    rewritten = []
    pairs: list[tuple[tuple[str, bool], exp.Expr]] = []
    unnamed = False
    reads_source = False
    for assignment in then.args["expressions"]:
        if isinstance(assignment, exp.EQ):
            target, value = assignment.this, assignment.expression
        else:
            # `UPDATE SET *` is a bare Star with no value beside it, where
            # `UPDATE SET t.* = s.*` is an EQ of two star columns (probed on
            # 30.18.0). Both assign every source column.
            target, value = assignment, None
        named = _named_columns(target)
        if named is None:
            return "unreadable"
        if not named:
            # A star target names no column, so there is nothing to pair a
            # value with and nothing to report as a restriction.
            reads_source = reads_source or value is None or _reads_source(value, target_alias)
            unnamed = True
            continue
        values = _members(value) or ([] if value is None else [value])
        reads_source = reads_source or any(_reads_source(v, target_alias) for v in values)
        columns.extend(named)
        paired = _pair(named, values, target_alias, dialect)
        if paired is None:
            return "unpairable"
        rewritten.extend(paired)
        pairs.extend(zip(named, values, strict=True))
    return _BranchWrite(
        columns=tuple(columns),
        rewritten=tuple(rewritten),
        reads_source=reads_source,
        pairs=tuple(pairs),
        unnamed=unnamed,
    )


def _reads_source(value: exp.Expr, target_alias: tuple[str, bool]) -> bool:
    """Whether a written value takes anything from the source row at all.

    `DEFAULT` parses to a `Var` and a constant to a `Literal` (probed on
    30.18.0); neither holds a column. A branch every one of whose values is
    of that kind — `INSERT DEFAULT VALUES`, `VALUES (DEFAULT, DEFAULT)`,
    `SET t.is_deleted = TRUE` — is not a narrower version of what dbt's merge
    does but a different job, so `merge_pass` refuses it rather than convert
    it with a caveat.
    """
    if isinstance(value, exp.Star):
        return True
    for column in value.find_all(exp.Column):
        if _qualifies_to(column, target_alias):
            continue
        return True
    return False


def _add_unique(columns: list[tuple[str, bool]], column: tuple[str, bool]) -> None:
    """Append `column` unless `columns` already names it.

    Deduped by `naming.same_identifier`, so two unquoted spellings fold
    case-insensitively (`t.CITY` after `t.city` adds nothing) while a quoted
    spelling never folds into an unquoted one — a quoted identifier's case is
    significant in every dialect that respects quoting.
    """
    name, quoted = column
    if not any(same_identifier(name, quoted, seen, seen_quoted) for seen, seen_quoted in columns):
        columns.append(column)


def _merge_branches(node: exp.Merge, dialect: str | None) -> _MergeBranches:
    """Read the MERGE's WHEN branches — the half of the statement that says
    what it does to a row, and the half `merge_pass` used to ignore entirely.

    dbt's merge incremental strategy performs exactly two actions, always:
    update a row matching `unique_key` with every column the model selects,
    and insert a row matching none. There is no third branch and no
    per-branch condition. So each WHEN branch is one of:

    - a matched `UPDATE` (`then` is `exp.Update`) — which dbt does too,
      except dbt updates *every* selected column, so a SET list naming
      particular columns is a restriction dbt will not honour and is
      collected into `updated_columns`.
    - an unmatched `INSERT` (`then` is `exp.Insert`) — which dbt does too,
      and again over every selected column, so an explicit target column
      list is the same kind of restriction and is collected into
      `inserted_columns`.
    - a branch whose target is not a column at all (`SET t.data['city'] =
      s.city`), collected verbatim into `unreadable`. What it assigns cannot
      be stated in dbt's terms — see `_named_columns`.
    - a branch whose column list and value list are of different lengths
      (`INSERT (id, city) VALUES (s.id)`), collected into `unpairable`:
      which column receives which value cannot be read from it.
    - a branch writing no value taken from the source at all (`INSERT (id,
      city) VALUES (DEFAULT, DEFAULT)`, `SET t.is_deleted = TRUE`),
      collected into `no_source_values` — see `_reads_source`.
    - an INSERT that names columns but supplies no values (`INSERT DEFAULT
      VALUES`), counted into `valueless_inserts`. It is counted rather than
      quoted because sqlglot re-renders it as `INSERT (DEFAULT)`, and a
      refusal that quotes SQL the user never wrote is its own small lie —
      see `_insert_without_values`.
    - anything else, collected verbatim into `unsupported`. `THEN DELETE`
      and `THEN DO NOTHING` both parse to an `exp.Var` holding the source
      text as written (so lowercase SQL gives `Var(this='delete')` —
      probed), and a `NOT MATCHED BY SOURCE` branch sets `When.source`
      (probed), whatever its action.

    dbt's merge can perform neither of the last two, so `merge_pass` refuses
    a MERGE carrying one rather than emitting a model that silently drops it.
    They are kept apart because they are refused for different reasons, and a
    refusal that misstates its reason is no better than a silent one.

    `conditions` collects each surviving branch's `WHEN ... AND <cond>`
    and any `WHERE` sqlglot attached to its action, because dbt applies its
    two actions to every row regardless of them.

    A target column named more than once (`SET t.city = s.a, t.CITY = s.b`,
    or once in each of two matched branches) is reported once, in the order
    it was written — see `_add_unique`. `restricted_updates` and
    `restricted_inserts` count the branches that named any column at all, so
    a caveat can say how many branches it is describing. A branch assigning
    every column (`SET t.* = s.*`) restricts nothing and is not counted: it
    is what dbt's merge does anyway, and counting it would claim the columns
    named are all the statement ever assigns.

    `rewritten` collects, across every converted branch, the columns whose
    value dbt will not reproduce when the body is the USING source unchanged
    — see `_from_source`. A projection reproduces them; see `_merge_caveats`.

    The last four fields feed `_merge_projection`, which narrows the model
    body to the columns this MERGE writes. `unnamed` quotes each converted
    branch that writes columns without naming them (`INSERT *`, `SET t.* =
    s.*`, a positional `INSERT VALUES`). `assignments` holds every named
    column with the value written to it, in the order written and not
    deduped, so two different values for one column stay visible.
    `update_sets` and `insert_sets` hold the columns each matched and each
    unmatched branch names, one entry per branch, because whether dbt writes
    a column the script did not is a question about each branch on its own.
    """
    unsupported: list[str] = []
    unreadable: list[str] = []
    unpairable: list[str] = []
    no_source_values: list[str] = []
    valueless_inserts = 0
    updates_matched = False
    inserts_unmatched = False
    restricted_updates = 0
    restricted_inserts = 0
    updated: list[tuple[str, bool]] = []
    inserted: list[tuple[str, bool]] = []
    rewritten: list[tuple[str, str]] = []
    conditions: list[str] = []
    unnamed: list[str] = []
    assignments: list[tuple[tuple[str, bool], exp.Expr]] = []
    update_sets: list[tuple[tuple[str, bool], ...]] = []
    insert_sets: list[tuple[tuple[str, bool], ...]] = []
    target_alias = _target_alias(node.this)
    for when in node.args["whens"].expressions:
        then = when.args["then"]
        if when.args["source"] or not isinstance(then, (exp.Update, exp.Insert)):
            unsupported.append(when.sql(dialect=dialect))
            continue
        if isinstance(then, exp.Insert) and _insert_without_values(then):
            valueless_inserts += 1
            continue
        write = _branch_write(then, target_alias, dialect)
        if write == "unreadable":
            unreadable.append(when.sql(dialect=dialect))
            continue
        if write == "unpairable":
            unpairable.append(when.sql(dialect=dialect))
            continue
        assert isinstance(write, _BranchWrite)  # the only two refusals are handled above
        if not write.reads_source:
            no_source_values.append(when.sql(dialect=dialect))
            continue
        named = list(write.columns)
        rewritten.extend(write.rewritten)
        assignments.extend(write.pairs)
        if write.unnamed:
            unnamed.append(when.sql(dialect=dialect))
        condition = when.args["condition"]
        if condition is not None:
            conditions.append(condition.sql(dialect=dialect))
        where = then.args.get("where")
        if where is not None:
            conditions.append(where.this.sql(dialect=dialect))
        if isinstance(then, exp.Insert):
            inserts_unmatched = True
            collected = inserted
            insert_sets.append(tuple(named))
            if named:
                restricted_inserts += 1
        else:
            updates_matched = True
            collected = updated
            update_sets.append(tuple(named))
            if named:
                restricted_updates += 1
        for column in named:
            _add_unique(collected, column)
    return _MergeBranches(
        unsupported=tuple(unsupported),
        unreadable=tuple(unreadable),
        unpairable=tuple(unpairable),
        no_source_values=tuple(no_source_values),
        valueless_inserts=valueless_inserts,
        updates_matched=updates_matched,
        inserts_unmatched=inserts_unmatched,
        restricted_updates=restricted_updates,
        restricted_inserts=restricted_inserts,
        updated_columns=tuple(name for name, _ in updated),
        inserted_columns=tuple(name for name, _ in inserted),
        rewritten=tuple(rewritten),
        conditions=tuple(conditions),
        unnamed=tuple(unnamed),
        assignments=tuple(assignments),
        update_sets=tuple(update_sets),
        insert_sets=tuple(insert_sets),
    )


def _restriction_phrase(count: int, table_name: str, clause: str, verb: str, named: str) -> str:
    """How many branches restrict themselves to which columns, worded so it
    stays true when the MERGE has other branches of the same kind.

    A MERGE can carry several matched branches and several unmatched ones, and
    only some of them need name columns. "dim_c's WHEN MATCHED branch assigns
    only city" is false twice over for a MERGE whose other matched branch
    assigns `t.* = s.*`: it is not *the* branch, and city is not all the
    statement assigns. The indefinite article and the count fix both.
    """
    if count == 1:
        return f"a {clause} branch of {table_name} {verb}s only {named}"
    return f"{count} {clause} branches of {table_name} {verb} only {named} between them"


@dataclass(frozen=True, slots=True)
class _Projection:
    """The columns a converted MERGE's model body selects — see
    `_merge_projection`.

    `keys` are the unique_key columns, as the ON clause names them on the
    target. `columns` pairs each target column the MERGE writes with the
    USING-source column written to it, keys first, then in the order the
    branches write them.
    """

    keys: tuple[tuple[str, bool], ...]
    columns: tuple[tuple[tuple[str, bool], exp.Column], ...]


def _identifier(column: exp.Column) -> tuple[str, bool]:
    """A column's name and whether it was written quoted."""
    identifier = column.this
    return column.name, bool(isinstance(identifier, exp.Identifier) and identifier.quoted)


def _names(column: tuple[str, bool], columns: tuple[tuple[str, bool], ...]) -> bool:
    """Whether `columns` names `column`, by `naming.same_identifier`."""
    name, quoted = column
    return any(
        same_identifier(name, quoted, other, other_quoted) for other, other_quoted in columns
    )


def _merge_projection(
    node: exp.Merge, branches: _MergeBranches, dialect: str | None
) -> _Projection | str:
    """The columns the model body selects, or why it cannot be narrowed to
    them — a clause that completes "This conversion does not narrow the model
    body to the columns that this MERGE writes. The reason is that ...".

    dbt's merge writes every column the model selects, on update and on
    insert alike. A body of `SELECT * FROM <source>` makes dbt write every
    column of the source, columns the MERGE never wrote. The body selects
    exactly what the MERGE writes when all of these hold:

    - the USING source is a table. A subquery USING is the user's own query;
      it becomes the body as written, and its own SELECT list says what it
      selects.
    - every converted branch names the columns it writes. `INSERT *`, `SET
      t.* = s.*` and a positional `INSERT VALUES` write columns this pass
      cannot list, and `SELECT *` is the body that matches them.
    - every value written, and the other side of every ON-clause key
      equality, is a plain column of the USING source: qualified to its
      alias (its bare name when unaliased), or unqualified, which
      `_from_source` reads as the source too. A constant, an expression, a
      DEFAULT or the target's own column has no source column to select.
    - each target column is written from one source column everywhere. `SET
      t.city = s.town` beside `INSERT (city) VALUES (s.city)` gives dbt two
      answers for one column and the model room for one.

    The keys come first, sourced from the ON clause, because the model must
    carry the unique_key column even when no branch writes it (a matched-only
    MERGE). A key the INSERT also writes must be written from the same
    source column. A target column written from a source column of another
    name is selected under the target's name (`s.name AS full_name`), so dbt
    writes it from the value the script wrote.
    """
    using = node.args["using"]
    if isinstance(using, exp.Subquery):
        return "the USING source is a subquery, and the subquery becomes the model body as written"
    if not isinstance(using, exp.Table):
        return f"the USING source ({using.sql(dialect=dialect)}) is not a table"
    if branches.unnamed:
        return (
            f"a WHEN branch writes columns but does not name them ({'; '.join(branches.unnamed)})"
        )
    source = _target_alias(using)
    key_pairs = [
        (_identifier(key), value) for key, value in _key_equalities(node, _target_alias(node.this))
    ]
    columns: list[tuple[tuple[str, bool], exp.Column]] = []
    for column, value in (*key_pairs, *branches.assignments):
        name = column[0]
        if not (
            isinstance(value, exp.Column)
            and not isinstance(value.this, exp.Star)
            and (not value.table or _qualifies_to(value, source))
        ):
            return (
                f"this MERGE writes {name} from {value.sql(dialect=dialect)}, which is not a "
                "column of the USING source"
            )
        seen = next((written for target, written in columns if _names(column, (target,))), None)
        if seen is None:
            columns.append((column, value))
        elif not _names(_identifier(value), (_identifier(seen),)):
            return (
                f"this MERGE writes {name} from {seen.sql(dialect=dialect)} in one place and "
                f"from {value.sql(dialect=dialect)} in another place"
            )
    return _Projection(
        keys=tuple(column for column, _ in key_pairs),
        columns=tuple(columns),
    )


def _merge_caveats(
    branches: _MergeBranches, table_name: str, projection: _Projection | str
) -> list[tuple[str, str, str]]:
    """Every way dbt's merge strategy will act differently from the branches
    this MERGE actually wrote, as `(decision name, action, reason)` triples.

    These are caveats, not refusals: the conversion still happens, and what
    changes is that its consequences are on the record instead of being
    discovered in production. Each names the difference in dbt's own terms so
    the reader can decide whether the converted model is still the job they
    meant.

    The column caveats depend on the model body. With a `_Projection` the
    body selects exactly the columns the MERGE writes, so a branch differs
    from dbt only in the selected columns it does not write itself: a
    matched branch in the non-key columns it leaves alone (a key column is
    rewritten to the value it was matched on), an unmatched branch in the
    columns it does not list. Those are named. The values caveat goes
    entirely: a projection exists only when every value is a plain source
    column, so each one `_from_source` flagged is a differently named source
    column, and the projection's alias makes dbt write it as the script did.
    Without a projection the body is the USING source unchanged, and each
    column caveat says why it was not narrowed.

    No `merge_update_columns` config is emitted for the restricted-SET case:
    adapter support for it varies and the adapter isn't known at convert
    time, so emitting it would be a guess. It is named in prose as the
    user's option instead.
    """
    caveats: list[tuple[str, str, str]] = []
    if not branches.inserts_unmatched:
        caveats.append(
            (
                "merge.no_insert_branch",
                f"caveat: {table_name} has no WHEN NOT MATCHED branch, but the converted "
                "model will insert rows that match nothing",
                "dbt's merge incremental strategy always inserts a row that matches no "
                "unique_key. This MERGE acts only on rows that already exist. So the "
                "converted model inserts rows that the script never inserted",
            )
        )
    if not branches.updates_matched:
        caveats.append(
            (
                "merge.no_update_branch",
                f"caveat: {table_name} has no WHEN MATCHED THEN UPDATE branch, but the "
                "converted model will update every row matching its unique_key",
                "dbt's merge incremental strategy always updates a row that matches "
                "unique_key, with every column that the model selects. The only action of "
                "this MERGE is to insert rows that match nothing. So the converted model "
                "overwrites rows that the script did not change",
            )
        )
    restore = (
        "The adapter-specific merge_update_columns config restores the restriction where "
        "the adapter supports it. The tool does not emit that config, because the "
        "adapter is not known at convert time"
    )
    if isinstance(projection, _Projection):
        selected = [column for column, _ in projection.columns]
        overwritten = [
            column
            for column in selected
            if not _names(column, projection.keys)
            and any(not _names(column, named) for named in branches.update_sets)
        ]
        defaulted = [
            column
            for column in selected
            if any(not _names(column, named) for named in branches.insert_sets)
        ]
        if overwritten:
            phrase = _restriction_phrase(
                branches.restricted_updates,
                table_name,
                "WHEN MATCHED",
                "assign",
                ", ".join(branches.updated_columns),
            )
            extra = ", ".join(name for name, _ in overwritten)
            caveats.append(
                (
                    "merge.update_columns",
                    f"caveat: {phrase}, but the converted model updates {extra} in every "
                    "matched row",
                    "dbt's merge incremental strategy updates a matched row with every column "
                    "that the model selects. The model selects every column that this MERGE "
                    "writes in any branch. So dbt writes a column that one branch writes into "
                    "every matched row. The overwrite includes the rows of a branch that does "
                    f"not write that column. {restore}",
                )
            )
        if defaulted:
            phrase = _restriction_phrase(
                branches.restricted_inserts,
                table_name,
                "WHEN NOT MATCHED",
                "insert",
                ", ".join(branches.inserted_columns),
            )
            extra = ", ".join(name for name, _ in defaulted)
            caveats.append(
                (
                    "merge.insert_columns",
                    f"caveat: {phrase}, but the converted model writes {extra} into every "
                    "inserted row",
                    "dbt's merge incremental strategy builds an inserted row from every column "
                    "that the model selects. The model selects every column that this MERGE "
                    "writes in any branch. So dbt writes a column from the USING source where "
                    "the INSERT of this MERGE left the target's default",
                )
            )
    else:
        unnarrowed = (
            "The tool does not narrow the model body to the columns that this MERGE "
            f"writes. The reason is that {projection}"
        )
        if branches.updated_columns:
            named = ", ".join(branches.updated_columns)
            phrase = _restriction_phrase(
                branches.restricted_updates, table_name, "WHEN MATCHED", "assign", named
            )
            caveats.append(
                (
                    "merge.update_columns",
                    f"caveat: {phrase}, but the converted model updates every column it selects",
                    "dbt's merge incremental strategy updates a matched row with every column "
                    "that the model selects, not with a chosen subset. So dbt overwrites the "
                    f"columns that this MERGE does not change, on every run. {unnarrowed}. "
                    f"{restore}",
                )
            )
        if branches.inserted_columns:
            named = ", ".join(branches.inserted_columns)
            phrase = _restriction_phrase(
                branches.restricted_inserts, table_name, "WHEN NOT MATCHED", "insert", named
            )
            caveats.append(
                (
                    "merge.insert_columns",
                    f"caveat: {phrase}, but the converted model inserts every column it selects",
                    "dbt's merge incremental strategy builds an inserted row from every column "
                    "that the model selects, not from a chosen subset. So dbt writes a column "
                    "from the model's own SELECT where the INSERT of this MERGE left the "
                    f"target's default. {unnarrowed}",
                )
            )
        if branches.rewritten:
            written = " and ".join(f"{column} from {value}" for column, value in branches.rewritten)
            caveats.append(
                (
                    "merge.assigned_values",
                    f"caveat: {table_name} writes {written}, not from the source's own column "
                    "of that name, but the converted model writes every column from its own "
                    "SELECT",
                    "dbt's merge incremental strategy writes each column of an updated or "
                    "inserted row from the model's own SELECT. The body of the model is the "
                    "USING source of this MERGE. The script takes some values from other "
                    "places: a constant, a DEFAULT, an expression, the target's own column, "
                    "or a source column of another name. So dbt replaces each of these "
                    "values with the source column of the same name, and the data in that "
                    "column changes",
                )
            )
    if branches.conditions:
        stated = "; ".join(branches.conditions)
        caveats.append(
            (
                "merge.branch_condition",
                f"caveat: {table_name} restricts a WHEN branch with a condition ({stated}), "
                "but the converted model applies dbt's merge to every row",
                "dbt's merge incremental strategy has no per-branch condition. The strategy "
                "updates every row that matches unique_key, and inserts every row that matches "
                "none, whatever a branch condition says. The tool names the condition here "
                "as evidence for a human to express again in the model's own SELECT. The "
                "tool never applies the condition",
            )
        )
    return caveats


def _merge_body(node: exp.Merge, projection: _Projection | str, dialect: str | None) -> str:
    """The model body: the columns the MERGE writes, read from its USING
    source, or that source unchanged when no projection could be derived.

    With a `_Projection`, each written column is selected from the USING
    table under the target column's name (see `_merge_projection`). Without
    one, a subquery USING (`USING (SELECT ...) AS s`) already *is* a query,
    so its inner query is used directly, and a plain table USING (`USING
    stg_c AS s`) is wrapped as `SELECT * FROM <table>`.
    """
    using = node.args["using"]
    if isinstance(projection, _Projection):
        selected: list[exp.Expr] = []
        for (name, quoted), value in projection.columns:
            if same_identifier(name, quoted, *_identifier(value)):
                selected.append(value.copy())
            else:
                selected.append(exp.alias_(value.copy(), exp.to_identifier(name, quoted=quoted)))
        query = exp.select(*selected).from_(using.copy())
    elif isinstance(using, exp.Subquery):
        query = using.this
    else:
        query = exp.select("*").from_(using.copy())
    return query.sql(dialect=dialect, pretty=True)


def merge_pass(state: PassState) -> PassState:
    """Convert a pending MERGE into an incremental model keyed on its ON clause.

    The ON clause's equality columns become the draft's `unique_key` (see
    `_merge_unique_key`) and the columns the MERGE writes, read from its USING
    source, become the model body (see `_merge_projection` and
    `_merge_body`). Whether that key actually identifies a row uniquely
    isn't decidable from the SQL alone (a MERGE still runs correctly even if
    `ON` picks out more than one existing row, just non-deterministically),
    so this is a tier-2 Decision: the user is asked to confirm the key, with
    "append every row" offered as the alternative to keeping the
    match/update semantics at all.

    What the MERGE's WHEN branches do is a separate question from what its
    ON clause keys on, and `_merge_branches` answers it. dbt's merge
    strategy performs its own two fixed actions — update a matched row with
    every column the model selects, insert a row that matches nothing — so a
    MERGE is only equivalent to it when it writes exactly those two
    branches, unconditionally, over every column. Every other shape either
    refuses or converts with the difference on the record:

    - a branch dbt cannot perform at all (`THEN DELETE`, `THEN DO NOTHING`,
      `WHEN NOT MATCHED BY SOURCE`) refuses the whole statement, since
      converting would drop what that branch does with nothing written down;
    - a branch assigning something other than a whole column (`SET
      t.data['city'] = s.city`) refuses for its own reason, recorded
      separately: dbt assigns whole columns, so the branch is not
      convertible and naming the column it touches would overstate it;
    - an `INSERT DEFAULT VALUES` branch refuses for a third reason of its
      own: it takes nothing from the source, so dbt's insert-from-SELECT has
      nothing to stand in for it;
    - a missing branch, a SET or INSERT column list naming particular
      columns, or a branch condition converts, each with its own caveat
      Decision naming what dbt will do differently (see `_merge_caveats`).

    A MERGE whose ON clause yields no extractable key can't be mapped to
    `unique_key` at all — dbt's merge strategy requires one. Two shapes
    refuse: no target-column = source-column equality at all (e.g. `ON 1 =
    1`, or every equality qualified to neither side of the target), and a
    disjunctive (OR-joined) ON clause, which has no `unique_key`
    representation regardless of what its equalities look like — see
    `_merge_unique_key`.

    A refused MERGE is left pending with a tier-2 Decision recording the
    refusal so it's never silently dropped. A statement that trips both
    refusals gets both Decisions: one reason recorded is not a licence to
    leave the other silent.
    """
    pending = list(state.pending)
    drafts = state.drafts
    decisions = list(state.decisions)
    consumed: set[int] = set()
    writers = _pending_writers(pending, state.dialect)
    for index, stmt in pending:
        if stmt.kind != "merge":
            continue
        node = _parse(stmt, state.dialect)
        assert isinstance(node, exp.Merge)  # classifier only assigns kind="merge" to this shape
        table = node.this
        assert isinstance(table, exp.Table)  # sqlglot's MERGE grammar always parses `this` as one
        target = _target_alias(table)
        branches = _merge_branches(node, state.dialect)
        keys, refusal_reason = _merge_unique_key(node, target)
        refused = False
        if branches.unsupported:
            refused = True
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "merge.unsupported_branch",
                    2,
                    action=(
                        f"deferred: MERGE INTO {table.name} has a WHEN branch that dbt's "
                        "merge incremental strategy cannot perform "
                        f"({'; '.join(branches.unsupported)})"
                    ),
                    reason=(
                        "dbt's merge incremental strategy performs exactly two actions. The "
                        "first action updates a row that matches unique_key, with every "
                        "column that the model selects. The second action inserts a row "
                        "that matches none. The strategy has no delete branch, no NOT "
                        "MATCHED BY SOURCE branch, and no way to leave a matched row "
                        "unchanged. So a model made from this MERGE would silently drop what "
                        "that branch does"
                    ),
                )
            )
        if branches.unreadable:
            refused = True
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "merge.unreadable_branch",
                    2,
                    action=(
                        f"deferred: MERGE INTO {table.name} has a WHEN branch that assigns "
                        "something other than a whole column "
                        f"({'; '.join(branches.unreadable)})"
                    ),
                    reason=(
                        "dbt's merge incremental strategy assigns whole columns, from the "
                        "model's own SELECT. The target of this branch is not a whole "
                        "column. The usual case is an assignment to a path inside a column, "
                        "for example SET t.data['city'] = s.city. dbt cannot perform that "
                        "assignment. A converted model would overwrite the whole column on "
                        "every run"
                    ),
                )
            )
        if branches.unpairable:
            refused = True
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "merge.unpairable_branch",
                    2,
                    action=(
                        f"deferred: MERGE INTO {table.name} has a WHEN branch naming a "
                        "different number of columns than values "
                        f"({'; '.join(branches.unpairable)})"
                    ),
                    reason=(
                        "the list of columns and the list of values in this branch have "
                        "different lengths. So the tool cannot read which column "
                        "receives which value. A converted model would state one reading of "
                        "the statement as if it were the only reading"
                    ),
                )
            )
        if branches.no_source_values:
            refused = True
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "merge.no_source_values_branch",
                    2,
                    action=(
                        f"deferred: MERGE INTO {table.name} has a WHEN branch that writes "
                        "no value from the source "
                        f"({'; '.join(branches.no_source_values)})"
                    ),
                    reason=(
                        "dbt's merge incremental strategy writes every column of an updated "
                        "or inserted row from the model's own SELECT. That SELECT is the "
                        "USING source of this MERGE. This branch writes only constants, "
                        "defaults or the target's own columns. So a converted model would "
                        "put source rows where the script deliberately put none. The result "
                        "is not a wider version of the same job. The result is a different "
                        "job"
                    ),
                )
            )
        if branches.valueless_inserts:
            refused = True
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "merge.valueless_insert_branch",
                    2,
                    action=(
                        f"deferred: MERGE INTO {table.name} has a WHEN NOT MATCHED branch "
                        "whose INSERT names target columns but supplies no values for them. "
                        "INSERT DEFAULT VALUES writes a row of the target's own column "
                        "defaults"
                    ),
                    reason=(
                        "dbt's merge incremental strategy builds an inserted row from every "
                        "column that the model selects. This branch takes nothing from the "
                        "source at all. So the model's SELECT has no source row to replace. "
                        "A converted model would write selected rows where the script wrote "
                        "defaults"
                    ),
                )
            )
        if refusal_reason is not None:
            refused = True
            if refusal_reason == "disjunctive":
                action = (
                    f"deferred: MERGE INTO {table.name} has no unique key that the "
                    "tool can extract from its ON clause. The ON clause is "
                    "disjunctive (OR), which has no unique_key representation"
                )
                reason = (
                    "the unique_key of dbt's merge incremental strategy is inherently a "
                    "conjunction of columns. A unique_key cannot express a disjunctive "
                    "(OR) match condition. A model made from it would silently change the match "
                    "semantics of the MERGE"
                )
            else:
                action = (
                    f"deferred: MERGE INTO {table.name} has no unique key that the "
                    "tool can extract from its ON clause"
                )
                reason = (
                    "dbt's merge incremental strategy requires a unique_key. An ON "
                    "clause with no target-column = source-column equality gives no "
                    "column to use as the unique_key"
                )
            decisions.append(_decision(stmt, index, "merge", 2, action=action, reason=reason))
        if refused:
            continue
        if written_earlier(drafts, writers, target_key(table), index):
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "merge.rebuilt_target",
                    2,
                    action=(
                        f"deferred: MERGE INTO {table.name} is one of several statements that "
                        f"write {table.name} in the SQL that the tool reads. Together they are "
                        "one multi-statement build (catalog 2.8, deferred to slice 6c)"
                    ),
                    reason=(
                        "an earlier statement in the SQL that the tool reads also writes this "
                        "target. Both statements run, and both leave rows in the target. "
                        "A dbt model is one SELECT. As a model, the MERGE would replace "
                        "what the other statement produces, or claim to be the whole of a "
                        "target that two statements write. A combination of the two would "
                        "be a query that the script never wrote"
                    ),
                )
            )
            continue
        projection = _merge_projection(node, branches, state.dialect)
        body = _merge_body(node, projection, state.dialect)
        draft = ModelDraft(
            name=table.name,
            qualified_name=qualified_name(table),
            identity=target_key(table),
            body=body,
            materialization="incremental",
            grants=(),
            source_indices=(index,),
            leading_comments=tuple(c.strip() for c in (node.comments or ())),
            incremental_strategy="merge",
            unique_key=keys,
        )
        drafts, verdict, existing = replace_draft(drafts, draft)
        consumed.add(index)
        if verdict is not None:
            assert existing is not None  # every non-None verdict has a prior draft
            decisions.append(
                _collision_decision(stmt, index, "merge", 2, table.name, draft, verdict, existing)
            )
        if verdict == "superseded":
            continue
        key_list = ", ".join(keys)
        merge_answer = merge_option(keys)
        performed = " and ".join(
            phrase
            for phrase, present in (
                ("updates matched rows", branches.updates_matched),
                ("inserts unmatched rows", branches.inserts_unmatched),
            )
            if present
        )
        # Every branch is an update, an insert, or unsupported (which refused
        # above), and sqlglot's grammar requires at least one branch for a
        # MERGE to parse at all — so at least one phrase always survives.
        assert performed
        decisions.append(
            _decision(
                stmt,
                index,
                "merge",
                2,
                action=(
                    f"MERGE INTO {table.name} became an incremental model "
                    f"(incremental_strategy='merge', {unique_key_config(keys)})"
                ),
                reason=(
                    "dbt's merge incremental strategy updates a row that matches unique_key "
                    "with every column that the model selects, and inserts a row that "
                    f"matches none. This MERGE {performed}"
                ),
                question=f"Does {key_list} uniquely identify a row in {table.name}?",
                plain_question=(
                    f"In {table.name}, is there only ever one row for each {key_list}?"
                ),
                chosen=merge_answer.label,
                options=(merge_answer, append_option())
                + ((verify_option(keys),) if len(keys) == 1 else ()),
                # `columns` and no `candidates`: every option this question
                # offers is already spelled with the key the ON clause named,
                # so none of them carries a `columns_prompt` and there is no
                # picker here to fill. Collecting candidates anyway would add
                # a field with no reader, and one that is misleading wherever
                # no projection is derived -- the body is then `SELECT * FROM
                # <source>`, whose star makes the honest answer empty. If a
                # keyless option is ever offered here, this is the decision
                # to remake.
                subject=Subject(table=table.name, columns=keys),
            )
        )
        for caveat_name, caveat_action, caveat_reason in _merge_caveats(
            branches, table.name, projection
        ):
            decisions.append(
                _decision(stmt, index, caveat_name, 2, action=caveat_action, reason=caveat_reason)
            )
    return PassState(
        pending=tuple((i, s) for i, s in pending if i not in consumed),
        drafts=drafts,
        decisions=tuple(decisions),
        dialect=state.dialect,
    )


def append_pass(state: PassState) -> PassState:
    """Convert a pending bare INSERT...SELECT (no column list) into an
    append incremental model.

    An INSERT with an explicit column list is Task 2's pairing target — this
    pass never touches one, exactly like it never touches an INSERT already
    consumed. What remains here, with no column list and no MERGE-style
    match/update logic, just appends whatever its SELECT returns, which is
    precisely dbt's `incremental_strategy="append"`.

    Reaching this pass does not by itself prove no TRUNCATE pairs with it,
    and a rebuild is guarded against twice because one check alone misses
    half the cases:

    - a TRUNCATE still *pending* on the same target means no pass could
      pair it — `truncate_insert_pass` pairs only on a confirmed-same
      target, so one qualifying its target to a different degree arrives
      here unpaired. Checked with the same `compare_targets` tri-state the
      DELETE check below uses; a confirmed and an unconfirmable match both
      defer.
    - a TRUNCATE that *did* pair is gone from `pending` entirely, having
      been consumed into a table draft. A second INSERT into that same
      target then sees no pending TRUNCATE at all, so `written_earlier`
      looks for the draft instead.

    Either way, converting would turn a script that wipes and repopulates
    into a table that only ever grows, which is the opposite of what it
    says.

    Whether that's actually correct — whether the model's own SELECT already
    filters to new rows, or every run will re-insert everything it selects —
    isn't decidable from the SQL alone, so this is a tier-2 Decision offering
    "merge on a unique key" as the alternative. If the SELECT carries a
    WHERE, honesty forbids guessing that it's the incremental filter (a
    dbt `{% if is_incremental() %}` guard is never synthesized around it):
    the WHERE is named verbatim in the reason as evidence for a human to
    confirm, nothing more.

    A pending DELETE on the same target, in the same file, means this INSERT
    isn't a bare append at all — it's one half of a delete+insert pair
    (catalog 2.3), which only replaces the deleted rows' slice. That is not
    what an append incremental does: an append re-inserts everything the
    model selects on every run, keeping rows outside the deleted slice too.
    Converting it anyway would silently change which rows survive a run, so
    a confirmed-same target is left pending — deferred to slice 6c — with a
    tier-2 Decision recording the deferral instead of a draft.

    "Same target" is decided by `naming.compare_targets`, never a bare
    `qualified_name` string match: two spellings that only differ by case
    (`DELETE FROM Events` / `INSERT INTO events`) are still the same table,
    and — the failure mode that actually matters — two spellings that
    qualify their target to different *degrees* (`DELETE FROM db.events` /
    `INSERT INTO events`) are not safely "different" either, since whether
    the unqualified one resolves to the same object depends on the
    session's default schema, not on the SQL text. `compare_targets`'s
    `"ambiguous"` outcome for that case is treated exactly like a confirmed
    match here — deferred, never append-converted — because guessing wrong
    ships an incremental with silently different semantics from the
    script; only a confirmed `"different"` lets the INSERT proceed.
    """
    pending = list(state.pending)
    drafts = state.drafts
    decisions = list(state.decisions)
    consumed: set[int] = set()
    writers = _pending_writers(pending, state.dialect)

    deletes: list[tuple[str, exp.Table]] = []
    truncates: list[tuple[str, exp.Table]] = []
    for _, stmt in pending:
        if stmt.kind not in ("delete", "truncate"):
            continue
        node = _parse(stmt, state.dialect)
        table = _target_of(node)
        if table is None:
            continue
        (deletes if stmt.kind == "delete" else truncates).append((stmt.raw.source_file, table))

    for index, stmt in pending:
        if stmt.kind != "insert_select":
            continue
        node = _parse(stmt, state.dialect)
        if isinstance(node.this, exp.Schema):
            continue  # column list: Task 2's pairing target, not this pass's concern
        table = _target_of(node)
        if table is None:
            continue
        # Not scoped to one source file, for the same reason `written_earlier`
        # is not: this check DECLINES to convert, where `truncate_insert_pass`
        # PAIRS two statements into one model. Pairing is a claim about
        # adjacency within a script; a TRUNCATE against this target makes the
        # INSERT part of a rebuild whichever file it was written in.
        truncated = {compare_targets(truncate_table, table) for _, truncate_table in truncates}
        if truncated & {"same", "ambiguous"}:
            confirmed = "same" in truncated
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "append",
                    2,
                    action=(
                        f"deferred: TRUNCATE + INSERT INTO {table.name} is a full rebuild, "
                        "not an append"
                        if confirmed
                        else f"deferred: TRUNCATE + INSERT INTO {table.name} may be a full "
                        "rebuild, but the qualification of their targets cannot confirm it"
                    ),
                    reason=(
                        "a TRUNCATE and INSERT pair replaces all the contents of the table "
                        "on every run, which is dbt's table materialization. An append "
                        "incremental keeps all the rows already in the table and adds to "
                        "them. So an append would change a rebuild into a table that only "
                        "ever grows. A pass that could pair the two statements declined to "
                        "pair them, so no pass converted the pair here. The tool "
                        "leaves the pair pending, and does not convert the pair into the "
                        "opposite of what it says"
                    ),
                )
            )
            continue
        comparisons = {compare_targets(delete_table, table) for _, delete_table in deletes}
        if "same" in comparisons:
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "append",
                    2,
                    action=(
                        f"deferred: DELETE + INSERT INTO {table.name} is a delete and insert "
                        "pair, which the tool does not convert (catalog 2.3, deferred "
                        "to slice 6c)"
                    ),
                    reason=(
                        "a DELETE and INSERT pair replaces only the rows that the DELETE "
                        "removed. An append incremental re-inserts everything that the model "
                        "selects on every run, and ignores the DELETE. So an append would "
                        "silently change which rows survive a run"
                    ),
                )
            )
            continue
        if "ambiguous" in comparisons:
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "append",
                    2,
                    action=(
                        f"deferred: DELETE + INSERT INTO {table.name} may be a delete and "
                        "insert pair, but the qualification of their targets cannot confirm "
                        "it (catalog 2.3)"
                    ),
                    reason=(
                        "a DELETE and this INSERT name the same bare table, but their "
                        "qualification differs enough that the SQL alone cannot confirm the "
                        "same target. The schema that an unqualified name resolves to depends "
                        "on the default schema of the session, not on the script. So the "
                        "tool leaves the statement pending for a human to confirm, and "
                        "does not guess either way"
                    ),
                )
            )
            continue
        select = node.expression
        if written_earlier(drafts, writers, target_key(table), index):
            decisions.append(
                _decision(
                    stmt,
                    index,
                    "append",
                    2,
                    action=(
                        f"deferred: INSERT INTO {table.name} is one of several statements that "
                        f"write {table.name} in the SQL that the tool reads. Together they are "
                        "one multi-statement build (catalog 2.8, deferred to slice 6c)"
                    ),
                    reason=(
                        "an earlier statement in the SQL that the tool reads also writes this "
                        "target. Both statements run, and both leave rows in the target. "
                        "A dbt model is one SELECT. As a model, this statement would "
                        "replace what the other statement produces, or claim to be the "
                        "whole of a target that two statements write. A combination of the "
                        "two would be a query that the script never wrote"
                    ),
                )
            )
            continue
        body = select.sql(dialect=state.dialect, pretty=True)
        draft = ModelDraft(
            name=table.name,
            qualified_name=qualified_name(table),
            identity=target_key(table),
            body=body,
            materialization="incremental",
            grants=(),
            source_indices=(index,),
            leading_comments=tuple(c.strip() for c in (node.comments or ())),
            incremental_strategy="append",
            unique_key=(),
        )
        drafts, verdict, existing = replace_draft(drafts, draft)
        consumed.add(index)
        if verdict is not None:
            assert existing is not None  # every non-None verdict has a prior draft
            decisions.append(
                _collision_decision(stmt, index, "append", 2, table.name, draft, verdict, existing)
            )
        if verdict == "superseded":
            continue
        # The alternative is described as the choice it is, not as the CLI
        # flag that happens to make it: this reason is rendered directly
        # above the options offering that same switch in-band, to readers
        # (the web layer among them) who have no command line to type it on.
        reason = (
            "an append incremental re-inserts everything that the model selects on every "
            "run, unless the model's own SELECT filters to new rows. A key on a column that "
            "identifies a row uniquely would make the model a merge incremental instead"
        )
        where = select.args.get("where") if isinstance(select, exp.Select) else None
        if where is not None:
            where_sql = where.this.sql(dialect=state.dialect)
            reason += (
                f". The SELECT already has a WHERE ({where_sql}). The tool names the "
                "WHERE here as the likely incremental filter, for a human to confirm. The "
                "tool does not apply the WHERE as that filter"
            )
        append_answer = append_option()
        decisions.append(
            _decision(
                stmt,
                index,
                "append",
                2,
                action=(
                    f"INSERT INTO {table.name} became an incremental model "
                    "(incremental_strategy='append')"
                ),
                reason=reason,
                question=(
                    "Should each run append every row, or deduplicate the rows on a unique key?"
                ),
                # `draft.name` is the INSERT's *destination*, and the sentence
                # has to name it as one. Wording it as where rows come from
                # ("every row it finds in revenue_events") contradicts the
                # model file written beside this Decision, whose body reads the
                # SELECT's tables and never reads the target at all.
                #
                # The second branch is `merge_option()`, which matches on a key
                # and *updates* the row it matched with every column the model
                # selects. Offering it as "only the ones it has not seen
                # before" describes an insert-only skip -- a behaviour this
                # engine does not produce, contradicted by the option's own
                # plain wording rendered directly below it and by the worked
                # example rendered below that.
                plain_question=(
                    "When this runs again tomorrow, should every row that it produces be "
                    f"added to {draft.name}, on top of the rows already there? Or should a "
                    "new row that matches a row already there update that row instead?"
                ),
                chosen=append_answer.label,
                options=(append_answer, merge_option(), verify_option()),
                # `candidates`, not `columns`: no key has been named yet --
                # that is the question -- and these are the columns it could
                # be answered with. Both merge options above leave their key
                # unsaid (`columns_prompt`), so without them a consumer has
                # nowhere but its own imagination to get one from.
                subject=Subject(
                    table=draft.name, candidates=_projected_columns(draft.body, state.dialect)
                ),
            )
        )
    return PassState(
        pending=tuple((i, s) for i, s in pending if i not in consumed),
        drafts=drafts,
        decisions=tuple(decisions),
        dialect=state.dialect,
    )
