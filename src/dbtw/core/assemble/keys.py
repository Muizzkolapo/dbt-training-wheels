"""The key of a model, proposed from its last SELECT (spec 14.3). No I/O.

The key of a model is the columns that have one row for each value: its grain
(spec 6.8.1). This module only proposes one. The key card in `assembler`
asks the person to confirm it, and only their answer asks for a key test.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.types import AssembledModel, SingularKeyTest
from dbtw.core.passes.types import Answer, Decision, Option, SchemaTest, Subject
from dbtw.core.projections import known_projections

# Which rule of spec 14.3 found the proposal. The key card names the rule in
# its reason, so the person can see where the proposal comes from.
KeyRule = Literal["group_by", "distinct", "id"]
# Where the key card's proposal comes from: a rule of `propose_key`, or the
# unique_key that the model already merges on (`merge`).
_Source = Literal["group_by", "distinct", "id", "merge"]

KEY_PREFIX = "assemble.key."
DBT_UTILS = "dbt_utils"

_ID_SUFFIX = "_id"


def propose_key(select: exp.Select, dialect: str | None) -> tuple[str, ...]:
    """The output column names that the key of `select` is, or () for none.

    The rules of spec 14.3, in order. The first rule that applies decides:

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
    3. Else the one column whose name ends in `_id` and that is not an
       aggregate. None, or more than one, gives no proposal: a guess between
       two columns is a guess.

    A star (`*` or `t.*`), or a column with no output name, hides columns.
    Where a rule needs every column, that gives no proposal.

    `dialect` is the dialect that `select` was read with. Two expressions are
    the same when they print the same SQL in that dialect.
    """
    return _proposal(select, dialect)[0]


def _proposal(select: exp.Select, dialect: str | None) -> tuple[tuple[str, ...], KeyRule | None]:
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

    names = _every_name(projections, allow_unnamed=True)
    if names is None:
        return (), None
    ids = [
        _name(p)
        for p in projections
        if _name(p).casefold().endswith(_ID_SUFFIX) and p.find(exp.AggFunc) is None
    ]
    if len(ids) == 1:
        return (ids[0],), "id"
    return (), None


def _name(projection: exp.Expr) -> str:
    """The output name of a projection: "" for none, "*" for a star."""
    return projection.alias_or_name


def _every_name(
    projections: list[exp.Expr], *, allow_unnamed: bool = False
) -> tuple[str, ...] | None:
    """Every output name, once each, or None when a star hides columns.

    A projection with no output name also gives None, unless `allow_unnamed`.
    The `_id` rule allows it: a column with no name cannot end in `_id`, and
    it hides no column name.
    """
    names: list[str] = []
    for projection in projections:
        name = _name(projection)
        if name == "*":
            return None
        if not name:
            if allow_unnamed:
                continue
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


def _proposal_for(model: AssembledModel, dialect: str | None) -> _Proposal:
    """The key that the card proposes for `model`.

    The unique_key that the model already merges on wins: a MERGE's ON
    clause, or the key that an answer to the incremental question (or
    `--unique-key`) named. That is the key that the person already gave, so
    the card proposes it rather than a second key. Else `propose_key` reads
    the body, which is still SQL here: the card is built before the rewrite.
    """
    if model.unique_key:
        return _Proposal(model.unique_key, "merge")
    try:
        node = sqlglot.parse_one(model.body, read=dialect)
    except SqlglotError:
        return _Proposal((), None)
    if not isinstance(node, exp.Select):
        return _Proposal((), None)
    keys, rule = _proposal(node, dialect)
    return _Proposal(keys, rule)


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
        f"{cols} is the one column of the last SELECT that ends in _id and is not an aggregate",
        f"{cols} is the only column in your query whose name ends in _id",
    )


def key_yes_option(keys: tuple[str, ...], model: str, has_dbt_utils: bool) -> Option:
    """The 'Yes' answer: the proposed key `keys` of `model` is the key.

    The effect names the test that the answer writes, which turns on the
    number of columns and on `dbt_utils` (spec 6.8.4).
    """
    cols = _cols(keys)
    if len(keys) == 1:
        effect = (
            f"This conversion declares the unique and not_null tests of dbt on {cols}, in "
            f"the .yml file of the model. The tests fail when two rows share a {cols}, or "
            f"when a row has no {cols}."
        )
        plain = f"A check fails if two rows ever have the same {cols}, or if a row has no {cols}."
    else:
        if has_dbt_utils:
            effect = (
                "This conversion declares the dbt_utils test unique_combination_of_columns on "
                f"{cols}. The test fails when two rows share the same values in these columns."
            )
        else:
            effect = (
                f"This conversion writes the test file {SingularKeyTest(model, keys).path}. "
                f"The test fails when two rows share the same values in {cols}."
            )
        plain = f"A check fails if two rows ever have the same values in {cols}."
    return Option(label="Yes", kind="key_yes", effect=effect, plain=plain)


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
            "This conversion declares the key tests on the columns that the answer "
            f"names{instead}. "
            "One column gets the unique and not_null tests of dbt. Several columns get one "
            "test that checks them together."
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
            "This conversion declares no key test. The pull request summary says that the "
            "key is not known."
        ),
        plain=(
            "This tool adds no check of the rows. The summary of your change says that "
            "nobody knows which columns make one row unique."
        ),
    )


def key_question(
    draft_name: str, model: AssembledModel, dialect: str | None, has_dbt_utils: bool
) -> Decision:
    """The key card of `model`, as no answer leaves it (spec 14.3).

    Keyed by the draft name, as the layer question is, so a held answer
    survives an answer that renames the model. The options are what an
    answer is checked against. "Yes" is offered only with a proposal: with
    none there is nothing to say yes to.
    """
    return _card(draft_name, model, dialect, has_dbt_utils, None, None)


def settle_key(
    question: Decision,
    model: AssembledModel,
    dialect: str | None,
    has_dbt_utils: bool,
    answer: Answer | None,
) -> KeyOutcome:
    """The key card of `model` as `answer` leaves it, and the key tests it asks for.

    An answer that `question` does not offer, or "Change it" with no columns,
    settles nothing here: `assemble` refuses both at its check of every
    answer, with the message that names the mistake.
    """
    assert question.subject is not None  # every key card names its model
    draft_name = question.subject.table
    option = (
        next((o for o in question.options if o.label == answer.label), None) if answer else None
    )
    if option is None or option.kind == "key_unknown" or answer is None:
        return KeyOutcome(
            card=_card(draft_name, model, dialect, has_dbt_utils, option, None),
            tests=(),
            singular=None,
            unknown=True,
        )
    if option.kind == "key_yes":
        keys = question.subject.columns
    else:
        keys = tuple(dict.fromkeys(answer.columns))
        if not keys:
            return KeyOutcome(
                card=_card(draft_name, model, dialect, has_dbt_utils, None, None),
                tests=(),
                singular=None,
                unknown=True,
            )
    tests: tuple[SchemaTest, ...] = ()
    singular: SingularKeyTest | None = None
    if len(keys) == 1:
        tests = (
            SchemaTest(model.name, keys[0], "unique"),
            SchemaTest(model.name, keys[0], "not_null"),
        )
    elif has_dbt_utils:
        tests = (SchemaTest(model.name, "", "unique_combination_of_columns", keys),)
    else:
        singular = SingularKeyTest(model.name, keys)
    return KeyOutcome(
        card=_card(draft_name, model, dialect, has_dbt_utils, option, keys),
        tests=tests,
        singular=singular,
        unknown=False,
    )


def _card(
    draft_name: str,
    model: AssembledModel,
    dialect: str | None,
    has_dbt_utils: bool,
    taken: Option | None,
    stated: tuple[str, ...] | None,
) -> Decision:
    """The key card. `taken` is the option that the answer took, None for no
    answer. `stated` is the key that the answer gives, None for no key."""
    proposal = _proposal_for(model, dialect)
    proposed = _cols(proposal.keys)
    options = (
        (key_yes_option(proposal.keys, model.name, has_dbt_utils),) if proposal.keys else ()
    ) + (key_change_option(bool(proposal.keys)), key_unknown_option())
    unknown = options[-1]

    if proposal.keys:
        question = f"Is {proposed} the key?"
        plain_question = f"Is there only one row for each {proposed}?"
        why, plain_why = _why(proposal)
        found = f"This conversion proposes {proposed}, because {why}."
    else:
        question = f"Which columns make one row of {draft_name} unique?"
        plain_question = f"Which columns have a different value on every row of {draft_name}?"
        plain_why = ""
        found = "This conversion cannot propose a key from the last SELECT of this model."

    if stated is None:
        said = (
            "The answer is 'I do not know'." if taken is not None else "No answer confirms a key."
        )
        outcome = f"{said} So this conversion declares no key test for this model."
        action = f"no key test for {model.name}: the key is not known"
        plain_said = (
            "You do not know the key." if taken is not None else "Nobody confirmed the key."
        )
        plain_outcome = f"{plain_said} So this tool adds no check of it."
        if not proposal.keys:
            plain_outcome += " Name the columns, or answer that you do not know."
    else:
        cols = _cols(stated)
        said = f"The answer names {cols} as the key."
        if len(stated) == 1:
            outcome = (
                f"{said} So this conversion declares the unique and not_null tests of dbt "
                f"on {cols}."
            )
            action = f"declared the unique and not_null tests on {cols} for {model.name}"
            plain_outcome = (
                f"A check now fails if two rows have the same {cols}, or if a row has no {cols}."
            )
        elif has_dbt_utils:
            outcome = (
                f"{said} So this conversion declares the dbt_utils test "
                "unique_combination_of_columns on these columns."
            )
            action = f"declared dbt_utils.unique_combination_of_columns on {cols} for {model.name}"
            plain_outcome = f"A check now fails if two rows have the same values in {cols}."
        else:
            path = SingularKeyTest(model.name, stated).path
            outcome = (
                f"{said} The project does not have dbt_utils, and the unique test of dbt checks "
                f"one column. So this conversion writes the test file {path}."
            )
            action = f"wrote {path}, a test that {cols} is unique in {model.name}"
            plain_outcome = (
                f"A check now fails if two rows have the same values in {cols}. This tool "
                "writes the check in a file of its own."
            )

    grain = stated if stated is not None else proposal.keys
    if grain:
        opening = f"One row for each {_cols(grain)}."
        if stated is not None and taken is not None and taken.kind == "key_change":
            source = "You named these columns."
        else:
            source = f"This tool proposes this because {plain_why}."
    else:
        opening = "This tool cannot tell from your query which columns make one row unique."
        source = ""
    plain_reason = " ".join(part for part in (opening, source, plain_outcome) if part)

    return Decision(
        key=f"{KEY_PREFIX}{draft_name}",
        tier=2,
        action=action,
        reason=(f"The key of a model is the columns that identify one row. {found} {outcome}"),
        plain_reason=plain_reason,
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
