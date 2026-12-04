"""The seed card: a fixed list typed in the SQL, offered as a seed (spec 7.2). No I/O.

Spec 7.2 seed rule: a fixed list of at most 1,000 rows, typed in the SQL. Two
shapes are offered.

1. A CTE whose body is a `VALUES` list with column names: `WITH m(a, b) AS
   (VALUES ...)` or `WITH m AS (SELECT * FROM (VALUES ...) AS t(a, b))`. sqlglot
   reads the first form as the second, so one check covers both.
2. A simple `CASE <column> WHEN <literal> THEN <literal> ... [ELSE <literal>]
   END AS <name>` with five or more branches, as one item of a SELECT list.

Each card is a tier-2 question with Decline as the default (spec 6.8.6): the
list stays in the SQL, and the body is the body that came in, byte for byte.
Accept writes the rows to a seed, and the body reads the seed by its bare
name. The assembler's resolve and rewrite stage turns that name into
`{{ ref('<seed>') }}`, the same way it turns a model name into `ref()`.

A card is offered only when the seed gives the same result as the SQL for
every row. Each rule below that refuses a card is there for that reason.

- Every cell is a literal: a whole number, a text, TRUE or FALSE, or NULL. A
  decimal is refused: a CSV loader can read `1.50` as a float, which is not
  the decimal that the SQL wrote.
- Each column holds one kind of literal, and at least one cell is not NULL.
  The CSV file has no types, so the loader infers one type for each column.
- A text must read back as text. dbt reads an empty cell and `null` as NULL,
  so those texts are refused, and so is a text with a space at an end or a
  line break. dbt infers one type for each column of a seed, from all of its
  cells. A column of `01` and `02` is read as numbers, and a column of `true`
  and `false` as booleans. So a text column must hold at least one text that
  no other type reads: one with a letter in it that is not a number, a date
  or a word such as `true` or `yes`. Then the whole column is text.
- For a CASE: no two WHEN codes are the same (the first match wins in a
  CASE, and a join would return two rows), no code is NULL, and a THEN is
  NULL only when there is no ELSE (`coalesce` cannot tell a NULL value from
  a missing code).
- For a CASE: the SELECT has a FROM, no GROUP BY, no aggregate outside a
  window, no bare `*` (it would also return the two columns of the seed), and
  no column called `code` or `value` without a table name (the join adds
  two columns with those names).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbtw.core.assemble.types import SeedFile
from dbtw.core.naming import is_model_name
from dbtw.core.passes.types import Answer, Decision, Option, Subject

MAX_ROWS = 1000
MIN_BRANCHES = 5

_CellKind = Literal["int", "text", "bool", "null"]
_DIGITS = re.compile(r"\d+")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# Texts that a seed loader reads as NULL, a boolean or a number.
_NOT_TEXT = frozenset(
    {"null", "none", "true", "false", "t", "f", "yes", "no", "y", "n", "nan", "inf", "infinity"}
)
# The columns that the join of a CASE seed adds to the SELECT.
_SEED_COLUMNS = ("code", "value")


@dataclass(frozen=True, slots=True)
class _Cell:
    kind: _CellKind
    text: str  # the cell as the CSV file holds it; "" for NULL


@dataclass(frozen=True, slots=True)
class _Card:
    """One list that the body types out, before a question is asked about it."""

    kind: Literal["values", "case"]
    part: str  # the CTE name, or the output column name of the CASE
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    node: exp.CTE | exp.Alias
    select: exp.Select | None  # the SELECT that holds the CASE
    operand: str  # the CASE column as the SQL wrote it; "" for a VALUES card
    otherwise: str  # the ELSE literal as SQL, or "NULL"; "" for a VALUES card


@dataclass(frozen=True, slots=True)
class SeedCards:
    """What the seed cards of one model asked, and what the answers changed.

    `body` is the body that came in when no card was accepted. `offered` is
    the seed name of each card, accepted or not, so the caller can keep two
    models of one run from offering one name.
    """

    body: str
    questions: tuple[Decision, ...]
    seeds: tuple[SeedFile, ...]
    offered: tuple[str, ...]


def seed_cards(
    model: str,
    body: str,
    dialect: str | None,
    answers: Mapping[str, Answer],
    *,
    folder: str | None,
    team_seeds: tuple[str, ...],
    prefix: str | None,
    taken: frozenset[str],
    shown: str,
) -> SeedCards:
    """The seed cards of the model `model`, and its body after the answers.

    `model` is the name of the draft: the keys and the seed names hold it,
    so a held answer and a seed file keep their names when a prefix answer
    renames the model. `shown` is the final name of the model, which the
    texts and the description of the seed use.

    `folder` is the first seed path of the project, or None when the project
    has none, and then no card is offered. `team_seeds` are the seed names of
    the project, and `prefix` is the prefix that they share, or None.
    `taken` holds the casefolded names that a seed must not take: the models
    and seeds of the project, and the models and seeds of this run.
    """
    nothing = SeedCards(body=body, questions=(), seeds=(), offered=())
    if folder is None:
        return nothing
    try:
        tree = sqlglot.parse_one(body, read=dialect)
    except SqlglotError:
        return nothing

    in_body = _names_in(tree)
    questions: list[Decision] = []
    seeds: list[SeedFile] = []
    offered: list[str] = []
    parts: set[str] = set()
    accepted: list[tuple[_Card, str]] = []
    for card in (*_values_cards(tree), *_case_cards(tree)):
        name = _seed_name(model, card.part, prefix)
        folded = name.casefold() if name else ""
        if (
            name is None
            or card.part.casefold() in parts
            or folded in taken
            or folded in in_body
            or folded in {n.casefold() for n in offered}
        ):
            continue
        parts.add(card.part.casefold())
        offered.append(name)
        path = f"{folder}/{name}.csv"
        question = _question(model, shown, card, name, path, team_seeds, prefix)
        answer = answers.get(question.key)
        accept = question.options[1]
        if answer is not None and answer.label == accept.label:
            question = _accepted(question, shown, card, name, path)
            accepted.append((card, name))
            seeds.append(
                SeedFile(
                    name=name,
                    path=path,
                    yml_path=f"{folder}/{name}.yml",
                    header=card.header,
                    rows=card.rows,
                    description=f"The fixed list {card.part} from the SQL of {shown}.",
                )
            )
        questions.append(question)

    if not accepted:
        return SeedCards(body=body, questions=tuple(questions), seeds=(), offered=tuple(offered))
    for card, name in accepted:
        _apply(card, name)
    return SeedCards(
        body=tree.sql(dialect=dialect, pretty=True),
        questions=tuple(questions),
        seeds=tuple(sorted(seeds, key=lambda s: s.name)),
        offered=tuple(offered),
    )


def lists_in_step(step_body: exp.Expr | None, folder: str | None) -> tuple[str, ...]:
    """The name of each fixed list in the query of a CTE step that a seed card offers.

    A reuse or a clean copy of the step takes the step out of its model, and
    each such list goes with it: the seed card of the model goes away. The
    reuse card and the clean-copy card say so before the person accepts.
    `folder` is the first seed path of the project, or None: with no seed
    path, no seed card is offered, and no list is named. A direct step has
    no query of its own (None): its lists stay in the main SELECT.
    """
    if step_body is None or folder is None:
        return ()
    cards = (*_values_cards(step_body), *_case_cards(step_body))
    return tuple(dict.fromkeys(card.part for card in cards))


def list_caution(lists: tuple[str, ...], moves_to: str | None) -> tuple[str, str]:
    """The CAUTION of a reuse card (`moves_to` None) or of a clean-copy card, in two registers.

    A reuse removes the step, so the seed card of each list goes away. A
    clean copy moves the step to the model `moves_to`, so each seed card asks
    again for that model. Empty texts when `lists` is empty.
    """
    if not lists:
        return "", ""
    one = len(lists) == 1
    names = lists[0] if one else f"{', '.join(lists[:-1])} and {lists[-1]}"
    held = (
        f"The step holds the fixed list {names}, and a seed card offers it."
        if one
        else f"The step holds the fixed lists {names}, and seed cards offer them."
    )
    part = (
        f"The list {names} is part of this step, and another question asks to put it in a "
        "file of its own."
        if one
        else f"The lists {names} are part of this step, and other questions ask to put them "
        "in files of their own."
    )
    if moves_to is None:
        then = (
            "If you accept, the step goes away, and that seed card goes away too."
            if one
            else "If you accept, the step goes away, and those seed cards go away too."
        )
        plain_then = (
            "If you say yes here, that question goes away."
            if one
            else "If you say yes here, those questions go away."
        )
    else:
        then = (
            f"If you accept, the list moves to {moves_to}, and its seed card asks again "
            f"for {moves_to}."
            if one
            else f"If you accept, the lists move to {moves_to}, and their seed cards ask "
            f"again for {moves_to}."
        )
        plain_then = (
            f"If you say yes here, that question moves to {moves_to} and asks again."
            if one
            else f"If you say yes here, those questions move to {moves_to} and ask again."
        )
    return f"CAUTION: {held} {then}", f"CAUTION: {part} {plain_then}"


# -- detection --------------------------------------------------------------


def _values_cards(tree: exp.Expr) -> Iterator[_Card]:
    for cte in tree.find_all(exp.CTE, bfs=False):
        found = _values_list(cte)
        if found is not None:
            header, rows = found
            yield _Card(
                kind="values",
                part=cte.alias_or_name,
                header=header,
                rows=rows,
                node=cte,
                select=None,
                operand="",
                otherwise="",
            )


def _values_list(cte: exp.CTE) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]] | None:
    select = cte.this
    if not isinstance(select, exp.Select):
        return None
    used = {key for key, value in select.args.items() if value}
    if used != {"expressions", "from_"}:
        return None
    if len(select.expressions) != 1 or not isinstance(select.expressions[0], exp.Star):
        return None
    values = select.args["from_"].this
    if not isinstance(values, exp.Values):
        return None
    cte_alias = cte.args.get("alias")
    values_alias = values.args.get("alias")
    columns = (cte_alias.columns if cte_alias is not None else []) or (
        values_alias.columns if values_alias is not None else []
    )
    header = tuple(column.name for column in columns)
    if not header or len({h.casefold() for h in header}) != len(header):
        return None
    tuples = values.expressions
    if not 1 <= len(tuples) <= MAX_ROWS:
        return None
    rows: list[list[_Cell]] = []
    for row in tuples:
        if not isinstance(row, exp.Tuple) or len(row.expressions) != len(header):
            return None
        cells = [_cell(node) for node in row.expressions]
        if any(cell is None for cell in cells):
            return None
        rows.append([cell for cell in cells if cell is not None])
    for index in range(len(header)):
        if _kind_of([row[index] for row in rows]) is None:
            return None
    return header, tuple(tuple(cell.text for cell in row) for row in rows)


def _case_cards(tree: exp.Expr) -> Iterator[_Card]:
    for select in tree.find_all(exp.Select, bfs=False):
        if not _joinable(select):
            continue
        for item in select.expressions:
            if not isinstance(item, exp.Alias) or not isinstance(item.this, exp.Case):
                continue
            found = _case_list(item.this)
            if found is not None:
                rows, otherwise = found
                operand = item.this.args["this"]
                yield _Card(
                    kind="case",
                    part=item.alias,
                    header=_SEED_COLUMNS,
                    rows=rows,
                    node=item,
                    select=select,
                    operand=operand.sql(),
                    otherwise=otherwise,
                )


def _case_list(case: exp.Case) -> tuple[tuple[tuple[str, ...], ...], str] | None:
    operand = case.args.get("this")
    if not isinstance(operand, exp.Column) or isinstance(operand.this, exp.Star):
        return None
    branches = case.args.get("ifs") or []
    if len(branches) < MIN_BRANCHES:
        return None
    codes = [_cell(branch.this) for branch in branches]
    values = [_cell(branch.args.get("true")) for branch in branches]
    default = case.args.get("default")
    otherwise = _Cell("null", "") if default is None else _cell(default)
    if otherwise is None:
        return None
    code_cells = [cell for cell in codes if cell is not None]
    value_cells = [cell for cell in values if cell is not None]
    if len(code_cells) != len(codes) or len(value_cells) != len(values):
        return None
    if any(cell.kind == "null" for cell in code_cells) or _kind_of(code_cells) is None:
        return None
    if len({cell.text for cell in code_cells}) != len(code_cells):
        return None
    value_kind = _kind_of(value_cells)
    if value_kind is None or otherwise.kind not in ("null", value_kind):
        return None
    if otherwise.kind != "null" and any(cell.kind == "null" for cell in value_cells):
        return None
    rows = tuple(
        (code.text, value.text) for code, value in zip(code_cells, value_cells, strict=True)
    )
    return rows, "NULL" if default is None else default.sql()


def _joinable(select: exp.Select) -> bool:
    """True when a LEFT JOIN to a seed can be added to `select` with no other change."""
    if not select.args.get("from_") or select.args.get("group"):
        return False
    if any(isinstance(item, exp.Star) for item in select.expressions):
        return False
    for item in select.expressions:
        for agg in item.find_all(exp.AggFunc):
            if agg.find_ancestor(exp.Window) is None:
                return False
    for key, value in select.args.items():
        if key == "with_" or not value:
            continue
        for arg in value if isinstance(value, list) else [value]:
            if not isinstance(arg, exp.Expr):
                continue
            for column in arg.find_all(exp.Column):
                if not column.table and column.name.casefold() in _SEED_COLUMNS:
                    return False
    return True


def _cell(node: exp.Expr | None) -> _Cell | None:
    """The CSV cell of a literal, or None when the node is not one a seed holds exactly."""
    if isinstance(node, exp.Null):
        return _Cell("null", "")
    if isinstance(node, exp.Boolean):
        return _Cell("bool", "true" if node.this else "false")
    negative = isinstance(node, exp.Neg)
    if negative and node is not None:
        node = node.this
    if not isinstance(node, exp.Literal):
        return None
    if node.is_string:
        return None if negative or not _safe_text(node.this) else _Cell("text", node.this)
    if not _DIGITS.fullmatch(node.this):
        return None
    number = int(node.this)
    return _Cell("int", str(-number if negative else number))


def _safe_text(text: str) -> bool:
    """True when a seed loader reads `text` back as itself in a text column."""
    return (
        bool(text)
        and text == text.strip()
        and text.casefold() != "null"
        and ("\n" not in text and "\r" not in text)
    )


def _only_text(text: str) -> bool:
    """True when no type other than text reads `text`, so its column is text."""
    if text.casefold() in _NOT_TEXT or _ISO_DATE.match(text):
        return False
    if not any(ch.isalpha() for ch in text):
        return False
    try:
        float(text.replace(",", ""))
    except ValueError:
        return True
    return False


def _kind_of(cells: list[_Cell]) -> _CellKind | None:
    """The one kind of literal in a column, or None when a seed cannot hold the column.

    None for two kinds, for no kind (every cell NULL), and for a text column
    that a loader could read as another type.
    """
    kinds = {cell.kind for cell in cells} - {"null"}
    if len(kinds) != 1:
        return None
    kind: _CellKind = next(cell.kind for cell in cells if cell.kind != "null")
    if kind == "text" and not any(_only_text(cell.text) for cell in cells if cell.kind == "text"):
        return None
    return kind


def _names_in(tree: exp.Expr) -> set[str]:
    """Every table name, alias and CTE name in the body, casefolded."""
    names = {table.name.casefold() for table in tree.find_all(exp.Table)}
    names |= {alias.name.casefold() for alias in tree.find_all(exp.TableAlias) if alias.name}
    return names


def _seed_name(model: str, part: str, prefix: str | None) -> str | None:
    name = f"{model}_{part}"
    if prefix and not name.startswith(prefix):
        name = f"{prefix}{name}"
    return name if is_model_name(name) else None


# -- the rewrite ------------------------------------------------------------


def _apply(card: _Card, name: str) -> None:
    """Change the parsed body so it reads the seed `name` in place of the list."""
    if isinstance(card.node, exp.CTE):
        cte = card.node
        cte.set("this", exp.select("*").from_(exp.Table(this=exp.to_identifier(name))))
        cte.set("alias", exp.TableAlias(this=exp.to_identifier(card.part)))
        return
    select, item = card.select, card.node
    if select is None:
        raise ValueError(f"the CASE card {card.part} has no SELECT. This error is a dbtw bug.")
    case = item.this
    operand = case.args["this"]
    default = case.args.get("default")
    select.join(
        exp.Table(
            this=exp.to_identifier(name),
            alias=exp.TableAlias(this=exp.to_identifier(name)),
        ),
        on=exp.EQ(this=exp.column("code", table=name), expression=operand.copy()),
        join_type="LEFT",
        copy=False,
    )
    item.set(
        "this",
        exp.Coalesce(
            this=exp.column("value", table=name),
            expressions=[default.copy() if default is not None else exp.Null()],
        ),
    )


# -- the question -----------------------------------------------------------


def _rows(count: int) -> str:
    return "1 row" if count == 1 else f"{count:,} rows"


def _naming(name: str, team_seeds: tuple[str, ...], prefix: str | None) -> str:
    """The sentence that says where the seed name comes from."""
    if not team_seeds:
        return (
            f"The seed name is {name}. This project has no seeds yet, so this tool did "
            "not look for a prefix."
        )
    if prefix:
        return (
            f"The seed name is {name}, with the prefix {prefix} that the seeds of this project use."
        )
    return f"The seed name is {name}. The seeds of this project share no prefix."


_LIMIT = (
    "A seed is for a short list that changes seldom, at most 1,000 rows. A large list, or a "
    "list that changes often, belongs in a table that a source declares. Each change to a "
    "seed is a change to the project files."
)
_PLAIN_LIMIT = (
    "Do this only for a short list that changes seldom. A large list, or a list that changes "
    "often, belongs in a database table. Each change to the file is a change to your project, "
    "and another person reviews it."
)
_SEED = (
    "A dbt seed is a CSV file in the project. dbt loads it as a table, and a model reads it "
    "with ref()."
)


def keep_list_option() -> Option:
    """The Decline answer of a seed card: the list stays in the SQL (spec 6.8.6)."""
    return Option(
        label="keep the list in the SQL",
        kind="decline",
        effect="The list stays in the model as the SQL wrote it. The model reads no seed.",
        plain="The list stays in your SQL as you wrote it. This tool writes no extra file.",
    )


def values_seed_option(name: str, path: str, cte: str) -> Option:
    """The Accept answer of a seed card for the VALUES list in the CTE `cte`."""
    return Option(
        label="make it a seed",
        kind="accept",
        effect=(
            f"dbt loads {path} as the table {name}. The WITH part {cte} reads it with "
            f"`ref('{name}')` in place of the list."
        ),
        plain=(
            f"This tool writes the rows to the file {path}. Your SQL reads the rows from "
            "that file in place of the list."
        ),
    )


def case_seed_option(name: str, path: str, column: str, operand: str, otherwise: str) -> Option:
    """The Accept answer of a seed card for the CASE that makes `column`.

    `operand` is the CASE column as SQL, and `otherwise` is the ELSE literal
    as SQL, or `NULL` for a CASE with no ELSE.
    """
    return Option(
        label="make it a seed",
        kind="accept",
        effect=(
            f"dbt loads {path} as the table {name}, with the columns code and value. The model "
            f"reads it with a left join on `{name}.code = {operand}`. The column "
            f"{column} becomes `COALESCE({name}.value, {otherwise})`."
        ),
        plain=(
            f"This tool writes each code and its value to the file {path}. Your SQL finds the "
            f"value of each code in that file. A code that is not in the file gets {otherwise}, "
            "as in your SQL."
        ),
    )


def _question(
    model: str,
    shown: str,
    card: _Card,
    name: str,
    path: str,
    team_seeds: tuple[str, ...],
    prefix: str | None,
) -> Decision:
    count = len(card.rows)
    naming = _naming(name, team_seeds, prefix)
    decline = keep_list_option()
    if card.kind == "values":
        accept = values_seed_option(name, path, card.part)
        return Decision(
            key=f"assemble.seed.{model}.{card.part}",
            model=model,
            tier=2,
            action=f"kept the list {card.part} in {shown} as written",
            reason=(
                f"The WITH part {card.part} in {shown} is a fixed list of {_rows(count)} that "
                f"the SQL types out. {_SEED} {_LIMIT} {naming}"
            ),
            plain_reason=(
                f"{card.part} is a list of {_rows(count)} that your SQL types out. This tool can "
                "put the rows in a file of their own in your project. Then your SQL reads the "
                f"rows from that file. {_PLAIN_LIMIT}"
            ),
            source_file="",
            line_start=0,
            line_end=0,
            question=f"Make the list {card.part} a seed?",
            plain_question=f"Put the list {card.part} in a file of its own?",
            options=(decline, accept),
            chosen=decline.label,
            subject=Subject(table=card.part, columns=card.header),
        )
    accept = case_seed_option(name, path, card.part, card.operand, card.otherwise)
    return Decision(
        key=f"assemble.seed.{model}.{card.part}",
        model=model,
        tier=2,
        action=f"kept the CASE for {card.part} in {shown} as written",
        reason=(
            f"The column {card.part} in {shown} comes from a CASE that maps {count} codes of "
            f"{card.operand} to values. {_SEED} A left join to the seed gives the same value "
            f"for each row. {_LIMIT} {naming}"
        ),
        plain_reason=(
            f"{card.part} comes from a list of {count} codes that your SQL types out. This tool "
            "can put the codes and their values in a file of their own in your project. Then "
            f"your SQL finds each value in that file. {_PLAIN_LIMIT}"
        ),
        source_file="",
        line_start=0,
        line_end=0,
        question=f"Make the list of codes for {card.part} a seed?",
        plain_question=f"Put the codes for {card.part} in a file of their own?",
        options=(decline, accept),
        chosen=decline.label,
        subject=Subject(table=card.part, columns=card.header),
    )


def _accepted(question: Decision, shown: str, card: _Card, name: str, path: str) -> Decision:
    """The seed card as the answer "accept" leaves it.

    Only the action and the chosen label change. Every other field, `model`
    too, stays as the question has it, so the card stays in its model's group.
    """
    what = f"the list {card.part}" if card.kind == "values" else f"the codes for {card.part}"
    return replace(
        question,
        action=f"moved {what} in {shown} to the seed {name} ({path})",
        chosen=question.options[1].label,
    )
