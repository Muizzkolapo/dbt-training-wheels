"""The key of a model, proposed from its last SELECT (spec 14.3). No I/O.

The key of a model is the columns that have one row for each value: its grain
(spec 6.8.1). This module only proposes one. The key card in `assembler`
asks the person to confirm it, and only their answer asks for a key test.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.types import AssembledModel, SingularKeyTest
from dbtw.core.context import ProjectContext
from dbtw.core.passes.types import Answer, Decision, Option, SchemaTest, Subject
from dbtw.core.projections import known_projections

# Which rule found the proposal. The key card names the rule in its reason,
# so the person can see where the proposal comes from.
KeyRule = Literal["group_by", "distinct", "source_unique"]
# Where the key card's proposal comes from: a rule of `propose_key`, or the
# unique_key that the model already merges on (`merge`).
_Source = Literal["group_by", "distinct", "source_unique", "merge"]

# The columns that a team `unique` test checks, for each raw table that the
# team declares as a source. The key is the relation that a script names:
# (schema, table identifier), case-folded (`known_keys`).
KnownKeys = Mapping[tuple[str, str], tuple[str, ...]]

KEY_PREFIX = "assemble.key."
DBT_UTILS = "dbt_utils"


def known_keys(ctx: ProjectContext) -> dict[tuple[str, str], tuple[str, ...]]:
    """The tested key columns of each declared raw table, by the relation it reads.

    From the `unique` tests of the team on its sources (`ProjectContext.source_keys`).
    A relation with no such test is not in the result.
    """
    found: dict[tuple[str, str], list[str]] = {}
    for source in ctx.existing_sources:
        for source_name, table, column in ctx.source_keys:
            if (source_name, table) != (source.source_name, source.table):
                continue
            columns = found.setdefault((source.schema.casefold(), source.identifier.casefold()), [])
            if column not in columns:
                columns.append(column)
    return {relation: tuple(columns) for relation, columns in found.items()}


def propose_key(select: exp.Select, dialect: str | None, known: KnownKeys) -> tuple[str, ...]:
    """The output column names that the key of `select` is, or () for none.

    A proposal must be a column set that has one row for each value. These
    rules, in order. The first rule that applies decides:

    1. A `GROUP BY` gives one row for each group, so its columns are the key.
       Each `GROUP BY` item must be a column that the SELECT returns (by its
       position, by the same expression, or by its output name). When one is
       not, the grain is a column that nobody can test, so there is no
       proposal, and the rules below do not apply either. `ROLLUP`, `CUBE`
       and `GROUPING SETS` add subtotal rows, so they give no proposal.
       `GROUP BY ALL` groups by every column that is not an aggregate.
    2. A `SELECT DISTINCT` gives one row for each distinct row, so all of its
       columns are the key. `DISTINCT ON (...)` gives one row for each value
       of its own columns, so those are the key.
    3. Else, when the SELECT reads one raw table and joins nothing, a column
       of that table that a team `unique` test checks (`known`), returned as
       it is (with or without a new name). A filter keeps it unique.
    4. Else no proposal. A column name says nothing about the grain: in a
       copy of order items, `order_id` is on many rows (persona round after
       S4, finding 4). So the tool does not guess from names.

    A star (`*` or `t.*`), or a column with no output name, hides columns.
    Where a rule needs every column, that gives no proposal.

    `dialect` is the dialect that `select` was read with. Two expressions are
    the same when they print the same SQL in that dialect.
    """
    return _proposal(select, dialect, known)[0]


def _proposal(
    select: exp.Select, dialect: str | None, known: KnownKeys
) -> tuple[tuple[str, ...], KeyRule | None]:
    projections = list(select.selects)
    group = select.args.get("group")
    if isinstance(group, exp.Group):
        if group.args.get("all"):
            names = _all_unaggregated(projections)
        else:
            names = _returned_all(group.expressions, projections, dialect)
        return (names, "group_by") if names else ((), None)

    distinct = select.args.get("distinct")
    if isinstance(distinct, exp.Distinct):
        on = distinct.args.get("on")
        if on is not None:
            items = on.expressions if isinstance(on, exp.Tuple) else [on]
            names = _returned_all(items, projections, dialect)
        else:
            names = _every_name(projections)
        return (names, "distinct") if names else ((), None)

    tested = _tested_key(select, projections, known)
    return ((tested,), "source_unique") if tested else ((), None)


def _tested_key(select: exp.Select, projections: list[exp.Expr], known: KnownKeys) -> str | None:
    """The output name of a tested key column of the one raw table that `select` reads.

    None when the SELECT joins, reads more than one table, or reads a table
    with no tested key, or when it returns no tested key column as it is.
    An aggregate collapses rows, so a SELECT with one returns no key here.
    """
    source = select.args.get("from_")
    if not isinstance(source, exp.From) or select.args.get("joins") or select.args.get("laterals"):
        return None
    table = source.this
    if not isinstance(table, exp.Table) or not table.db:
        return None
    columns = known.get((table.db.casefold(), table.name.casefold()), ())
    tested = {column.casefold() for column in columns}
    if not tested or any(p.find(exp.AggFunc) is not None for p in projections):
        return None
    for projection in projections:
        column = projection.unalias()
        if isinstance(column, exp.Column) and column.name.casefold() in tested:
            name = _usable(_name(projection))
            if name is not None:
                return name
    return None


def _name(projection: exp.Expr) -> str:
    """The output name of a projection: "" for none, "*" for a star."""
    return projection.alias_or_name


def _every_name(projections: list[exp.Expr]) -> tuple[str, ...] | None:
    """Every output name, once each, or None when a star or a projection with
    no output name hides columns.

    The `DISTINCT` rule and `GROUP BY ALL` of `propose_key` need every column,
    so a hidden column gives no proposal there.
    """
    names: list[str] = []
    for projection in projections:
        name = _name(projection)
        if name == "*" or not name:
            return None
        if name not in names:
            names.append(name)
    return tuple(names)


def _all_unaggregated(projections: list[exp.Expr]) -> tuple[str, ...]:
    if _every_name(projections) is None:
        return ()
    names: list[str] = []
    for projection in projections:
        if projection.find(exp.AggFunc) is None and _name(projection) not in names:
            names.append(_name(projection))
    return tuple(names)


def _returned_all(
    items: list[exp.Expr], projections: list[exp.Expr], dialect: str | None
) -> tuple[str, ...]:
    """The output names of `items`, once each, or () when one is not returned."""
    names: list[str] = []
    for item in items:
        name = _returned(item, projections, dialect)
        if name is None:
            return ()
        if name not in names:
            names.append(name)
    return tuple(names)


def _returned(item: exp.Expr, projections: list[exp.Expr], dialect: str | None) -> str | None:
    """The output name of the projection that `item` groups by, or None."""
    if isinstance(item, exp.Literal) and not item.is_string:
        position = int(item.name) if item.name.isdigit() else 0
        if not 1 <= position <= len(projections):
            return None
        return _usable(_name(projections[position - 1]))

    text = item.sql(dialect=dialect)
    same = [p for p in projections if p.unalias().sql(dialect=dialect) == text]
    if len(same) == 1:
        return _usable(_name(same[0]))

    # `GROUP BY customer_id` beside `SELECT o.customer_id`, or beside an alias
    # `... AS customer_id`: the bare name that the SELECT returns. Only one
    # projection can have that name, else the name says nothing.
    if isinstance(item, exp.Column) and not item.table:
        named = [p for p in projections if _name(p).casefold() == item.name.casefold()]
        if len(named) == 1:
            return _usable(_name(named[0]))
    return None


def _usable(name: str) -> str | None:
    return name if name and name != "*" else None


@dataclass(frozen=True, slots=True)
class KeyOutcome:
    """The key card of one model, as an answer leaves it, and what it asks for.

    `tests` and `singular` are the key tests that the answer asks for. Both
    are empty when the key is not known, and then `unknown` is True.
    """

    card: Decision
    tests: tuple[SchemaTest, ...]
    singular: SingularKeyTest | None
    unknown: bool


@dataclass(frozen=True, slots=True)
class _Proposal:
    keys: tuple[str, ...]
    source: _Source | None


def _cols(keys: tuple[str, ...]) -> str:
    return ", ".join(keys)


def proposed_key(
    unique_key: tuple[str, ...], body: str, dialect: str | None, known: KnownKeys
) -> tuple[str, ...]:
    """The key that the key card proposes for a model with `unique_key` and `body`.

    The one rule for the key of a model. The key card shows it, and the key
    guard of the reuse card (`reuse.py`) reads it, so the two never disagree.
    `known` is `known_keys` of the project.
    """
    return _proposal_of(unique_key, body, dialect, known).keys


def key_card_key(draft_name: str) -> str:
    """The Decision key of the key card of the draft `draft_name`."""
    return f"{KEY_PREFIX}{draft_name}"


def settled_key(
    unique_key: tuple[str, ...],
    body: str,
    dialect: str | None,
    answer: Answer | None,
    known: KnownKeys,
) -> tuple[str, ...]:
    """The key that the key card settles on, with the answer `answer` to it (or None).

    "Change it" with columns settles on those columns. Every other answer,
    and no answer, leaves the key that the card proposes (`proposed_key`):
    a "Yes" confirms it, and "I do not know" keeps it as the key that a
    reuse must not remove. The key guard of the reuse card reads this key,
    so the guard and the card never disagree.
    """
    if answer is not None and answer.label == key_change_option().label and answer.columns:
        return tuple(dict.fromkeys(answer.columns))
    return proposed_key(unique_key, body, dialect, known)


def _proposal_for(model: AssembledModel, dialect: str | None, known: KnownKeys) -> _Proposal:
    """The key that the card proposes for `model`, and where it comes from."""
    return _proposal_of(model.unique_key, model.body, dialect, known)


def _proposal_of(
    unique_key: tuple[str, ...], body: str, dialect: str | None, known: KnownKeys
) -> _Proposal:
    """The proposal for a model that merges on `unique_key` (empty for none) with `body`.

    The unique_key that the model already merges on wins: a MERGE's ON
    clause, or the key that an answer to the incremental question (or
    `--unique-key`) named. That is the key that the person already gave, so
    the card proposes it rather than a second key. Else `propose_key` reads
    the body, which is still SQL here: the card is built before the rewrite.
    """
    if unique_key:
        return _Proposal(unique_key, "merge")
    try:
        node = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return _Proposal((), None)
    if not isinstance(node, exp.Select):
        return _Proposal((), None)
    keys, rule = _proposal(node, dialect, known)
    return _Proposal(keys, rule)


def _outer_caution(body: str, dialect: str | None, keys: tuple[str, ...]) -> tuple[str, str]:
    """A CAUTION for each key column that comes from the outer side of a join.

    A LEFT JOIN keeps a row with no match, and the columns of the joined
    table are NULL on it. So a key column from that table can be NULL, and
    its `not_null` test fails (issue #102). A RIGHT JOIN does the same to the
    tables before it, and a FULL JOIN to both sides. Two empty strings when
    no key column comes from such a table.
    """
    if not keys:
        return "", ""
    try:
        node = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return "", ""
    if not isinstance(node, exp.Select):
        return "", ""
    outer = _outer_tables(node)
    if not outer:
        return "", ""
    wanted = {key.casefold() for key in keys}
    found: list[tuple[str, str]] = []
    for projection in node.selects:
        column = projection.unalias()
        name = _name(projection)
        if (
            name.casefold() in wanted
            and isinstance(column, exp.Column)
            and column.table.casefold() in outer
        ):
            found.append((name, outer[column.table.casefold()]))
    caution = "".join(
        f" CAUTION: {name} comes from {table}, on the outer side of an outer join. "
        f"A row with no match there has no {name}, and the test `not_null` fails."
        for name, table in found
    )
    plain = "".join(
        f" CAUTION: {name} comes from {table}. Your query keeps a row that has no match "
        f"in {table}, and that row has no {name}. Then the check that every row has a "
        f"{name} fails."
        for name, table in found
    )
    return caution, plain


def _outer_tables(select: exp.Select) -> dict[str, str]:
    """The tables of `select` that an outer join can leave out: alias to name, case-folded keys."""
    source = select.args.get("from_")
    if not isinstance(source, exp.From):
        return {}
    seen: list[exp.Expr] = [source.this]
    outer: list[exp.Expr] = []
    for join in select.args.get("joins") or ():
        side = (join.side or "").upper()
        if side in ("LEFT", "FULL"):
            outer.append(join.this)
        if side in ("RIGHT", "FULL"):
            outer.extend(seen)
        seen.append(join.this)
    named: dict[str, str] = {}
    for table in outer:
        if isinstance(table, exp.Table):
            shown = ".".join(part for part in (table.db, table.name) if part)
            named[(table.alias_or_name).casefold()] = shown
    return named


def _candidates(body: str, dialect: str | None) -> tuple[str, ...]:
    """The output columns of `body` when all of them are known, else ().

    The same rule that `tier2._projected_columns` uses for the column picker
    of the incremental question, so the two pickers agree.
    """
    known = known_projections(body, dialect)
    if known is None:
        return ()
    names, has_star, has_unnamed = known
    if has_star or has_unnamed:
        return ()
    return tuple(dict.fromkeys(name for name, _quoted in names))


def _why(proposal: _Proposal) -> tuple[str, str]:
    """Why the card proposes its key, in the dbt register and in the plain one."""
    cols = _cols(proposal.keys)
    if proposal.source == "merge":
        return (
            f"this incremental model matches rows on the unique_key {cols}",
            f"this table matches new rows to the rows already in it on {cols}",
        )
    if proposal.source == "group_by":
        return (
            f"the last SELECT groups its rows by {cols}",
            f"your query makes one group of rows for each {cols}",
        )
    if proposal.source == "distinct":
        return (
            f"the last SELECT is a SELECT DISTINCT on {cols}",
            f"your query keeps one row for each different value of {cols}",
        )
    return (
        f"the last SELECT reads one raw table, and a unique test of the team checks {cols} "
        "in that table",
        f"your team checks that {cols} has a different value on each row of the raw table",
    )


def key_yes_option(
    keys: tuple[str, ...],
    model: str,
    has_dbt_utils: bool,
    test_folder: str | None,
    checked: bool = False,
) -> Option:
    """The 'Yes' answer: the proposed key `keys` of `model` is the key.

    The label and the answer id name `keys`, so a held "Yes" names the key
    that it confirms (`Option.confirms`). The effect names the test that the
    answer writes, which turns on the number of columns and on `dbt_utils`
    (spec 6.8.4). `test_folder` is the first test path of the project, None
    when the project has none.

    `checked` is True when the checked merge of the model already declares
    the unique test on `keys`. Then this answer declares no other test: only
    a test that the person chose is written, and nobody offered them
    not_null there.
    """
    cols = _cols(keys)
    if checked:
        effect = (
            f"{cols} is the key. The answer to the incremental question already declares "
            f"the test `unique` on {cols}. So this answer declares no other test."
        )
        plain = (
            f"{cols} is the key. The check that you asked for already fails if two rows "
            f"have the same {cols}."
        )
    elif len(keys) == 1:
        effect = (
            f"The tool declares the tests `unique` and `not_null` on {cols}, in "
            f"the .yml file of the model. The tests fail when two rows share a {cols}, or "
            f"when a row has no {cols}."
        )
        plain = f"A check fails if two rows ever have the same {cols}, or if a row has no {cols}."
    else:
        if has_dbt_utils:
            effect = (
                "The tool declares the dbt_utils test unique_combination_of_columns on "
                f"{cols}, and the test `not_null` on each of these columns. The tests fail "
                "when two rows share the same values in these columns, or when a row has no "
                "value in one of them."
            )
        elif test_folder is None:
            effect = (
                f"The tool must write a test file for {cols}. The project has no test "
                "folder, because test-paths in dbt_project.yml is empty. So the tool "
                "refuses this answer."
            )
        else:
            effect = (
                "The tool writes the test file "
                f"{SingularKeyTest(model, keys, test_folder).path}. "
                f"The test fails when two rows share the same values in {cols}, or when a "
                "row has no value in one of them."
            )
        plain = (
            f"A check fails if two rows ever have the same values in {cols}, or if a row "
            "has no value in one of them."
        )
        if not has_dbt_utils and test_folder is None:
            plain = (
                f"This tool must put the check of {cols} in a file of its own. Your project "
                "has no folder for such files, so this tool cannot take this answer."
            )
    return Option(label=f"Yes: {cols}", kind="key_yes", effect=effect, plain=plain, confirms=keys)


def key_change_option(has_proposal: bool = True) -> Option:
    """The 'Change it' answer: the key is the columns that the answer names.

    The label stays 'Change it' with no proposal too, so a held answer
    keeps its label when an answer elsewhere gives the model a proposal.
    """
    instead = " in place of the proposal" if has_proposal else ""
    return Option(
        label="Change it",
        kind="key_change",
        effect=(
            "The tool declares the key tests on the columns that the answer "
            f"names{instead}. "
            "One column gets two tests: no repeated value, and no empty value. Several "
            "columns get one test that checks them together."
        ),
        columns_prompt="the columns that together make one row unique",
        plain=(
            "You name the columns that make one row unique. A check then fails if two rows "
            "ever have the same values in those columns."
        ),
    )


def key_unknown_option() -> Option:
    """The 'I do not know' answer, which is the default: no key test."""
    return Option(
        label="I do not know",
        kind="key_unknown",
        effect=(
            "The tool declares no key test. The summary of your change says that the "
            "key is not known."
        ),
        plain=(
            "This tool adds no check of the rows. The summary of your change says that "
            "nobody knows which columns make one row unique."
        ),
    )


def key_question(
    draft_name: str,
    model: AssembledModel,
    dialect: str | None,
    has_dbt_utils: bool,
    test_folder: str | None,
    *,
    checked: bool,
    known: KnownKeys,
    team_rule: str | None,
) -> Decision:
    """The key card of `model`, as no answer leaves it (spec 14.3).

    Keyed by the draft name, as the layer question is, so a held answer
    survives an answer that renames the model. The options are what an
    answer is checked against. "Yes" is offered only with a proposal: with
    none there is nothing to say yes to. `checked` and `team_rule` are as
    `settle_key` says.
    """
    return _card(
        draft_name,
        model,
        dialect,
        has_dbt_utils,
        test_folder,
        None,
        None,
        checked=checked,
        known=known,
        team_rule=team_rule,
    )


def settle_key(
    question: Decision,
    model: AssembledModel,
    dialect: str | None,
    has_dbt_utils: bool,
    test_folder: str | None,
    answer: Answer | None,
    *,
    checked: bool,
    known: KnownKeys,
    team_rule: str | None,
) -> KeyOutcome:
    """The key card of `model` as `answer` leaves it, and the key tests it asks for.

    `checked` is True when the model merges on its unique_key and the answer
    to its incremental question asks dbt to check that key on every run. That
    answer says that the key is the merge key, so with no answer here the
    card is settled as a "Yes" to the merge key (ruling S4b-5). That "Yes"
    declares no test: the checked merge already declares the unique test,
    and only a test that the person chose is written.

    `team_rule` is the folder of `model` when team rule 2 asks for a key test
    there (spec 6.7.1: `ProjectContext.key_rule_folders`, for a fct_ or dim_
    model), else None. A card that leaves the model with no key test then
    says that the model does not follow the rule (persona round 6, X4).

    An answer that `question` does not offer, or "Change it" with no columns,
    settles nothing here: `assemble` refuses both at its check of every
    answer, with the message that names the mistake. `assemble` also refuses
    an answer that does not agree with the merge key, before it calls this.
    """
    assert question.subject is not None  # every key card names its model
    draft_name = question.subject.table
    yes = next((o for o in question.options if o.kind == "key_yes"), None)
    settled = answer is None and checked and yes is not None
    if settled:
        option: Option | None = yes
    else:
        option = (
            next((o for o in question.options if o.label == answer.label), None) if answer else None
        )

    def unknown(taken: Option | None) -> KeyOutcome:
        return KeyOutcome(
            card=_card(
                draft_name,
                model,
                dialect,
                has_dbt_utils,
                test_folder,
                taken,
                None,
                checked=checked,
                known=known,
                team_rule=team_rule,
            ),
            tests=(),
            singular=None,
            unknown=True,
        )

    if option is None or option.kind == "key_unknown":
        return unknown(option)
    if option.kind == "key_yes":
        keys = option.confirms
    else:
        assert answer is not None  # only an answer takes "Change it"
        keys = tuple(dict.fromkeys(answer.columns))
        if not keys:
            return unknown(None)
    tests: tuple[SchemaTest, ...] = ()
    singular: SingularKeyTest | None = None
    if checked and option.kind == "key_yes":
        # The checked merge already declares the unique test on the key.
        pass
    elif len(keys) == 1:
        tests = (
            SchemaTest(model.name, keys[0], "unique"),
            SchemaTest(model.name, keys[0], "not_null"),
        )
    elif has_dbt_utils:
        # The combination test checks repeated values only. A primary key has
        # no empty values either (persona round 6, X3).
        tests = (
            SchemaTest(model.name, "", "unique_combination_of_columns", keys),
            *(SchemaTest(model.name, key, "not_null") for key in keys),
        )
    elif test_folder is None:
        # `assemble` refuses this answer before it calls this function.
        return unknown(None)
    else:
        singular = SingularKeyTest(model.name, keys, test_folder)
    return KeyOutcome(
        card=_card(
            draft_name,
            model,
            dialect,
            has_dbt_utils,
            test_folder,
            option,
            keys,
            checked=checked,
            settled=settled,
            known=known,
            team_rule=team_rule,
        ),
        tests=tests,
        singular=singular,
        unknown=False,
    )


def _card(
    draft_name: str,
    model: AssembledModel,
    dialect: str | None,
    has_dbt_utils: bool,
    test_folder: str | None,
    taken: Option | None,
    stated: tuple[str, ...] | None,
    *,
    checked: bool,
    known: KnownKeys,
    team_rule: str | None,
    settled: bool = False,
) -> Decision:
    """The key card. `taken` is the option that the answer took, None for no
    answer. `stated` is the key that the answer gives, None for no key.
    `checked` is as `settle_key` says. `settled` is True when no answer was
    given here and the checked merge of the model settled the card as a
    "Yes"."""
    proposal = _proposal_for(model, dialect, known)
    proposed = _cols(proposal.keys)
    options = (
        (key_yes_option(proposal.keys, model.name, has_dbt_utils, test_folder, checked),)
        if proposal.keys
        else ()
    ) + (key_change_option(bool(proposal.keys)), key_unknown_option())
    unknown = options[-1]

    if proposal.keys:
        question = f"Is {proposed} the key?"
        plain_question = f"Is there only one row for each {proposed}?"
        why, plain_why = _why(proposal)
        found = f"The tool proposes {proposed}, because {why}."
    else:
        question = f"Which columns make one row of {model.name} unique?"
        plain_question = f"Which columns have a different value on every row of {model.name}?"
        plain_why = ""
        found = (
            "The tool proposes no key. The last SELECT has no GROUP BY and no "
            "DISTINCT, and no unique test of the team checks a column that it returns."
        )

    if stated is None:
        said = (
            "The answer is 'I do not know'." if taken is not None else "No answer confirms a key."
        )
        outcome = f"{said} So the tool declares no key test for this model."
        action = f"no key test for {model.name}: the key is not known"
        plain_said = (
            "You do not know the key." if taken is not None else "Nobody confirmed the key."
        )
        plain_outcome = f"{plain_said} So this tool adds no check of it."
        if team_rule is not None:
            rule = (
                f"The team rule for {team_rule} asks for a key test on each fct_ and dim_ "
                f"model. {model.name} gets no key test, so it does not follow that rule."
            )
            outcome = f"{outcome} {rule}"
            plain_outcome = f"{plain_outcome} {rule}"
        if not proposal.keys:
            plain_outcome += " Name the columns, or answer that you do not know."
    else:
        cols = _cols(stated)
        if settled:
            said = (
                f"The answer to the incremental question merges on {cols}, checked on every "
                "run. That answer confirms the key."
            )
        else:
            said = f"The answer names {cols} as the key."
        if checked and taken is not None and taken.kind == "key_yes":
            outcome = (
                f"{said} The checked merge already declares the test `unique` on {cols}. "
                "So the tool declares no other key test."
            )
            action = (
                f"the key of {model.name} is {cols}: the checked merge declares the unique "
                "test on it"
            )
            plain_outcome = (
                f"The check that you asked for already fails if two rows have the same {cols}."
            )
        elif len(stated) == 1:
            outcome = f"{said} So the tool declares the tests `unique` and `not_null` on {cols}."
            action = f"declared the unique and not_null tests on {cols} for {model.name}"
            plain_outcome = (
                f"A check now fails if two rows have the same {cols}, or if a row has no {cols}."
            )
        elif has_dbt_utils:
            outcome = (
                f"{said} So the tool declares the dbt_utils test "
                "unique_combination_of_columns on these columns, and the test `not_null` on "
                "each of them."
            )
            action = (
                f"declared dbt_utils.unique_combination_of_columns and not_null on {cols} "
                f"for {model.name}"
            )
            plain_outcome = (
                f"A check now fails if two rows have the same values in {cols}, or if a row "
                "has no value in one of them."
            )
        else:
            assert test_folder is not None  # `settle_key` gives no key without a folder
            path = SingularKeyTest(model.name, stated, test_folder).path
            outcome = (
                f"{said} The project does not have dbt_utils, and the test `unique` checks "
                f"one column. So the tool writes the test file {path}. The test also fails "
                "when a row has no value in one of these columns."
            )
            action = f"wrote {path}, a test that {cols} is unique and not empty in {model.name}"
            plain_outcome = (
                f"A check now fails if two rows have the same values in {cols}, or if a row "
                "has no value in one of them. This tool writes the check in a file of its own."
            )

    grain = stated if stated is not None else proposal.keys
    if grain:
        opening = f"One row for each {_cols(grain)}."
        if stated is not None and taken is not None and taken.kind == "key_change":
            source = "You named these columns."
        elif settled:
            source = (
                f"You asked for a check, on every run, that no two rows have the same "
                f"{_cols(grain)}."
            )
        else:
            source = f"This tool proposes this because {plain_why}."
    else:
        opening = (
            "This tool cannot tell which columns make one row unique. Your query does not "
            "show it, and your team has no check that shows it."
        )
        source = ""
    plain_reason = " ".join(part for part in (opening, source, plain_outcome) if part)
    caution, plain_caution = _outer_caution(model.body, dialect, grain)

    return Decision(
        key=key_card_key(draft_name),
        tier=2,
        action=action,
        reason=(
            f"The key of a model is the columns that identify one row. {found} {outcome}{caution}"
        ),
        plain_reason=f"{plain_reason}{plain_caution}",
        source_file="",
        line_start=0,
        line_end=0,
        question=question,
        plain_question=plain_question,
        chosen=(taken or unknown).label,
        options=options,
        subject=Subject(
            table=draft_name,
            columns=grain,
            candidates=_candidates(model.body, dialect),
        ),
        # The draft that the card is for. `assembler._assigned_models` maps it
        # to the final model name, so the card shows in its model's group.
        model=draft_name,
    )
