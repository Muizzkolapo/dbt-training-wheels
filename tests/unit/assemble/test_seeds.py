"""The seed card: a fixed list typed in the SQL, offered as a seed (spec 7.2).

Two shapes are offered: a CTE that is a `VALUES` list with column names, and a
simple `CASE <column> WHEN <literal> THEN <literal> ... END` with five or more
branches in a SELECT list. Decline is the default and keeps today's output.
Accept writes the rows to a seed and reads the seed with `ref()`.

The same-result tests run the script's own SQL and the accepted model's SQL in
DuckDB, with the seed loaded from the CSV text that emit writes, and compare
the two results with `EXCEPT ALL` both ways.
"""

from __future__ import annotations

import dataclasses
import re

import duckdb
import pytest
from tests.contexts import committed_context
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble import ProjectChange, UnknownAnswerError
from dbtw.core.assemble.seeds import list_caution
from dbtw.core.emit.render import render_seed_csv
from dbtw.core.naming import MODEL_NAME_MAX
from dbtw.core.passes import Answer, Decision, answer_for

VALUES_SELECT = (
    "WITH status_names(code, label) AS (VALUES (1, 'Placed'), (2, 'Shipped'), (3, 'Returned')) "
    "SELECT o.order_id, s.label FROM orders AS o LEFT JOIN status_names AS s ON s.code = o.status"
)
VALUES_SQL = f"INSERT INTO order_report {VALUES_SELECT};\n"

CASE_EXPR = (
    "CASE o.region WHEN 'N' THEN 'North' WHEN 'S' THEN 'South' WHEN 'E' THEN 'East' "
    "WHEN 'W' THEN 'West' WHEN 'C' THEN 'Central' {else_part}END"
)
CASE_SELECT = "SELECT o.order_id, {case} AS region_name FROM orders AS o"


def _case_sql(else_part: str = "ELSE 'Other' ") -> tuple[str, str]:
    select = CASE_SELECT.format(case=CASE_EXPR.format(else_part=else_part))
    return select, f"INSERT INTO region_report {select};\n"


def _seed_questions(change: ProjectChange) -> list[Decision]:
    return [d for d in change.decisions if d.key.startswith("assemble.seed.")]


def _accept(question: Decision) -> dict[str, Answer]:
    return {question.key: answer_for(question, "accept")}


def _decline(question: Decision) -> dict[str, Answer]:
    return {question.key: answer_for(question, "decline")}


# -- VALUES ---------------------------------------------------------------


def test_a_seed_name_longer_than_the_model_name_maximum_is_not_offered() -> None:
    """A seed has its name in the one name space of models and seeds. The seed
    name is `<model>_<list>`: a model name of the maximum length makes a seed
    name that is longer (`naming.MODEL_NAME_MAX`)."""
    model = "r" * MODEL_NAME_MAX
    assert _seed_questions(convert(f"INSERT INTO {model} {VALUES_SELECT};\n")) == []
    short = "r" * (MODEL_NAME_MAX - len("_status_names"))
    (question,) = _seed_questions(convert(f"INSERT INTO {short} {VALUES_SELECT};\n"))
    assert question.key == f"assemble.seed.{short}.status_names"


def test_a_values_list_is_offered_as_a_seed_and_declined_by_default() -> None:
    change = convert(VALUES_SQL)

    (question,) = _seed_questions(change)
    assert question.key == "assemble.seed.order_report.status_names"
    assert question.tier == 2
    assert [option.kind for option in question.options] == ["decline", "accept"]
    assert question.chosen == question.options[0].label
    assert question.question == "Make the list status_names a seed?"
    assert question.plain_question.endswith("?")
    assert question.subject is not None and question.subject.table == "status_names"
    # Both registers say why a large or often-changed list is not a seed.
    assert "1,000 rows" in question.reason and "often" in question.reason
    assert "often" in question.plain_reason
    # Nothing changed: no seed, and the list is still in the SQL.
    assert change.seeds == ()
    assert "VALUES" in change.models[0].body
    assert "ref('order_report" not in change.models[0].body


def test_declining_the_values_seed_gives_todays_output() -> None:
    pristine = convert(VALUES_SQL)
    (question,) = _seed_questions(pristine)

    declined = convert(VALUES_SQL, answers=_decline(question))

    assert declined.models[0].body == pristine.models[0].body
    assert declined.seeds == ()


def test_accepting_the_values_seed_writes_the_rows_and_reads_them_with_ref() -> None:
    (question,) = _seed_questions(convert(VALUES_SQL))

    change = convert(VALUES_SQL, answers=_accept(question))

    (seed,) = change.seeds
    assert seed.name == "order_report_status_names"
    assert seed.path == "seeds/order_report_status_names.csv"
    assert seed.yml_path == "seeds/order_report_status_names.yml"
    assert seed.header == ("code", "label")
    assert seed.rows == (("1", "Placed"), ("2", "Shipped"), ("3", "Returned"))
    body = change.models[0].body
    assert "{{ ref('order_report_status_names') }}" in body
    assert "VALUES" not in body.upper()
    # The CTE stays, and now reads the seed. The join to it is unchanged.
    assert re.search(r"status_names AS \(\s*SELECT\s+\*\s+FROM \{\{ ref\(", body)
    (answered,) = _seed_questions(change)
    assert answered.chosen == answered.options[1].label
    assert "order_report_status_names" in answered.action


def test_accepting_the_values_seed_gives_the_same_rows() -> None:
    (question,) = _seed_questions(convert(VALUES_SQL))
    change = convert(VALUES_SQL, answers=_accept(question))

    _assert_same_rows(VALUES_SELECT, change)


def test_a_values_list_of_1000_rows_is_offered_and_of_1001_rows_is_not() -> None:
    def sql(rows: int) -> str:
        values = ", ".join(f"({n}, 'name{n}')" for n in range(rows))
        return (
            f"INSERT INTO big_report WITH codes(code, name) AS (VALUES {values}) "
            "SELECT o.id, c.name FROM orders AS o JOIN codes AS c ON c.code = o.code;\n"
        )

    assert [q.key for q in _seed_questions(convert(sql(1000)))] == [
        "assemble.seed.big_report.codes"
    ]
    assert _seed_questions(convert(sql(1001))) == []


@pytest.mark.parametrize(
    ("values", "why"),
    [
        ("(1, 'a'), (2, UPPER('b'))", "a function call"),
        ("(1, 'a'), (1 + 1, 'b')", "an expression"),
        ("(1, 'a'), (2.5, 'b')", "a decimal"),
        ("(1, 'a'), ('2', 'b')", "two types in one column"),
        ("(1, '01'), (2, '02')", "a text column that a seed reads as numbers"),
        ("(1, 'true'), (2, 'false')", "a text column that a seed reads as booleans"),
        ("(1, 'a'), (2, 'null')", "a text that a seed reads as NULL"),
        ("(1, 'a'), (2, '')", "an empty text, which a seed reads as NULL"),
        ("(1, NULL), (2, NULL)", "a column with no value"),
    ],
)
def test_a_values_list_that_a_seed_cannot_hold_exactly_is_not_offered(
    values: str, why: str
) -> None:
    sql = (
        f"INSERT INTO odd_report WITH codes(code, name) AS (VALUES {values}) "
        "SELECT o.id, c.name FROM orders AS o JOIN codes AS c ON c.code = o.code;\n"
    )
    assert _seed_questions(convert(sql)) == [], why


def test_a_values_list_with_no_column_names_is_not_offered() -> None:
    sql = (
        "INSERT INTO odd_report WITH codes AS (VALUES (1, 'a'), (2, 'b')) "
        "SELECT o.id FROM orders AS o;\n"
    )
    assert _seed_questions(convert(sql)) == []


def test_a_values_list_named_in_the_table_alias_is_offered() -> None:
    sql = (
        "INSERT INTO alias_report WITH codes AS "
        "(SELECT * FROM (VALUES (1, 'a'), (-2, NULL), (3, 'c')) AS t(code, name)) "
        "SELECT o.id, c.name FROM orders AS o JOIN codes AS c ON c.code = o.code;\n"
    )
    (question,) = _seed_questions(convert(sql))

    (seed,) = convert(sql, answers=_accept(question)).seeds

    assert seed.header == ("code", "name")
    assert seed.rows == (("1", "a"), ("-2", ""), ("3", "c"))


# -- CASE -----------------------------------------------------------------


def test_a_long_case_is_offered_as_a_seed_and_declined_by_default() -> None:
    _, sql = _case_sql()
    change = convert(sql)

    (question,) = _seed_questions(change)
    assert question.key == "assemble.seed.region_report.region_name"
    assert [option.kind for option in question.options] == ["decline", "accept"]
    assert question.chosen == question.options[0].label
    assert question.question == "Make the list of codes for region_name a seed?"
    assert "often" in question.reason and "often" in question.plain_reason
    assert change.seeds == ()
    assert "CASE o.region" in change.models[0].body


def test_a_case_with_four_branches_is_not_offered() -> None:
    sql = (
        "INSERT INTO region_report SELECT o.order_id, CASE o.region WHEN 'N' THEN 'North' "
        "WHEN 'S' THEN 'South' WHEN 'E' THEN 'East' WHEN 'W' THEN 'West' END AS region_name "
        "FROM orders AS o;\n"
    )
    assert _seed_questions(convert(sql)) == []


@pytest.mark.parametrize(
    ("branch", "why"),
    [
        ("WHEN 'X' THEN o.other", "a column in a THEN"),
        ("WHEN UPPER('x') THEN 'Upper'", "a function in a WHEN"),
        ("WHEN 'N' THEN 'Again'", "a code that is already in the list"),
        ("WHEN 7 THEN 'Seven'", "a number code beside text codes"),
        ("WHEN 'X' THEN 7", "a number value beside text values"),
        ("WHEN 'X' THEN NULL", "a NULL value with an ELSE that is not NULL"),
    ],
)
def test_a_case_that_a_seed_cannot_replace_exactly_is_not_offered(branch: str, why: str) -> None:
    sql = (
        "INSERT INTO region_report SELECT o.order_id, CASE o.region WHEN 'N' THEN 'North' "
        "WHEN 'S' THEN 'South' WHEN 'E' THEN 'East' WHEN 'W' THEN 'West' WHEN 'C' THEN 'Central' "
        f"{branch} ELSE 'Other' END AS region_name FROM orders AS o;\n"
    )
    assert _seed_questions(convert(sql)) == [], why


def test_a_case_in_a_where_or_a_group_by_is_not_offered() -> None:
    case = CASE_EXPR.format(else_part="ELSE 'Other' ")
    where = (
        f"INSERT INTO region_report SELECT o.order_id FROM orders AS o WHERE {case} = 'North';\n"
    )
    grouped = (
        f"INSERT INTO region_counts SELECT {case} AS region_name, COUNT(*) AS n "
        f"FROM orders AS o GROUP BY {case};\n"
    )

    assert _seed_questions(convert(where)) == []
    assert _seed_questions(convert(grouped)) == []


def test_a_case_beside_a_star_is_not_offered() -> None:
    """`SELECT *` would also return the two columns of the seed."""
    case = CASE_EXPR.format(else_part="ELSE 'Other' ")
    sql = f"INSERT INTO region_report SELECT *, {case} AS region_name FROM orders AS o;\n"

    assert _seed_questions(convert(sql)) == []


def test_accepting_the_case_seed_writes_codes_and_values_and_joins_the_seed() -> None:
    _, sql = _case_sql()
    (question,) = _seed_questions(convert(sql))

    change = convert(sql, answers=_accept(question))

    (seed,) = change.seeds
    assert seed.name == "region_report_region_name"
    assert seed.header == ("code", "value")
    assert seed.rows == (
        ("N", "North"),
        ("S", "South"),
        ("E", "East"),
        ("W", "West"),
        ("C", "Central"),
    )
    body = change.models[0].body
    assert "CASE" not in body.upper()
    assert "LEFT JOIN {{ ref('region_report_region_name') }} AS region_report_region_name" in body
    assert "region_report_region_name.code = o.region" in body
    assert "COALESCE(region_report_region_name.value, 'Other') AS region_name" in body


@pytest.mark.parametrize("else_part", ["ELSE 'Other' ", ""], ids=["else", "no-else"])
def test_accepting_the_case_seed_gives_the_same_rows(else_part: str) -> None:
    select, sql = _case_sql(else_part)
    (question,) = _seed_questions(convert(sql))
    change = convert(sql, answers=_accept(question))

    _assert_same_rows(select, change)


def test_accepting_both_cards_of_one_model_applies_both() -> None:
    select = (
        "WITH status_names(code, label) AS (VALUES (1, 'Placed'), (2, 'Shipped')) "
        f"SELECT o.order_id, s.label, {CASE_EXPR.format(else_part='')} AS region_name "
        "FROM orders AS o LEFT JOIN status_names AS s ON s.code = o.status"
    )
    sql = f"INSERT INTO both_report {select};\n"
    questions = _seed_questions(convert(sql))
    assert [q.key for q in questions] == [
        "assemble.seed.both_report.status_names",
        "assemble.seed.both_report.region_name",
    ]

    answers = {k: v for q in questions for k, v in _accept(q).items()}
    change = convert(sql, answers=answers)

    assert [s.name for s in change.seeds] == [
        "both_report_region_name",
        "both_report_status_names",
    ]
    _assert_same_rows(select, change)


# -- names and answers ----------------------------------------------------


def test_the_seed_name_takes_the_prefix_that_the_teams_seeds_share() -> None:
    ctx = dataclasses.replace(context_for(), existing_seeds=("lkp_countries", "lkp_states"))
    (question,) = _seed_questions(convert(VALUES_SQL, context=ctx))

    (seed,) = convert(VALUES_SQL, context=ctx, answers=_accept(question)).seeds

    assert seed.name == "lkp_order_report_status_names"


def test_the_seed_name_takes_no_prefix_when_the_team_has_no_seeds() -> None:
    ctx = context_for()
    assert ctx.existing_seeds == ()
    (question,) = _seed_questions(convert(VALUES_SQL))

    (seed,) = convert(VALUES_SQL, answers=_accept(question)).seeds

    assert seed.name == "order_report_status_names"
    assert "no seeds" in question.reason


def test_a_seed_name_that_the_project_already_uses_is_not_offered() -> None:
    ctx = dataclasses.replace(context_for(), existing_seeds=("order_report_status_names",))

    assert _seed_questions(convert(VALUES_SQL, context=ctx)) == []


def test_the_seed_folder_is_the_first_seed_path_of_the_project() -> None:
    ctx = dataclasses.replace(context_for(), seed_paths=("data", "more_data"))
    (question,) = _seed_questions(convert(VALUES_SQL, context=ctx))

    (seed,) = convert(VALUES_SQL, context=ctx, answers=_accept(question)).seeds

    assert seed.path == "data/order_report_status_names.csv"


def test_an_answer_the_seed_card_does_not_offer_is_refused() -> None:
    (question,) = _seed_questions(convert(VALUES_SQL))

    with pytest.raises(UnknownAnswerError, match="does not offer"):
        convert(VALUES_SQL, answers={question.key: Answer(label="make it a source")})


# -- the same-result check ------------------------------------------------

_ORDERS = """
CREATE TABLE orders (order_id INTEGER, status INTEGER, region VARCHAR, code INTEGER, id INTEGER);
INSERT INTO orders VALUES
  (1, 1, 'N', 1, 1),
  (2, 2, 'S', 2, 2),
  (3, 3, 'C', 3, 3),
  (4, 9, 'Z', 9, 4),     -- a code that matches no row of the list
  (5, NULL, NULL, NULL, 5),  -- a NULL code
  (6, 1, 'W', 1, 6),
  (7, 2, 'E', 2, 7),
  (8, 2, 'N', 2, 8);
"""

_REF = re.compile(r"\{\{ ref\('([A-Za-z0-9_]+)'\) \}\}")


def _assert_same_rows(old_select: str, change: ProjectChange) -> None:
    """Run the script's SELECT and the model body in DuckDB and compare.

    Each seed is loaded from the CSV text that emit writes, read the way a
    CSV loader infers types. The body's `{{ ref('x') }}` becomes `x`.
    """
    assert change.seeds, "the check needs an accepted seed"
    (model,) = change.models
    new_select = _REF.sub(r"\1", model.body)
    assert "{{" not in new_select, new_select
    con = duckdb.connect()
    con.execute(_ORDERS)
    for seed in change.seeds:
        con.execute(
            f"CREATE TABLE {seed.name} AS SELECT * FROM read_csv(?, header = true)",
            [_csv_file(seed.name, render_seed_csv(seed))],
        )
    for first, second in ((old_select, new_select), (new_select, old_select)):
        extra = con.execute(f"SELECT * FROM ({first}) EXCEPT ALL SELECT * FROM ({second})")
        assert extra.fetchall() == [], f"rows of\n{first}\nnot in\n{second}"
    # Not a tautology: the check above is only as good as the rows it saw.
    # All 8 rows reach it, with an unmatched code and a NULL code among them.
    assert len(con.execute(old_select).fetchall()) == 8


def _csv_file(name: str, text: str) -> str:
    import tempfile
    from pathlib import Path

    path = Path(tempfile.mkdtemp(prefix="dbtw-seed-")) / f"{name}.csv"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_a_text_column_with_one_plain_text_keeps_a_text_that_looks_like_a_number() -> None:
    """dbt infers one type for each column. One plain text makes the column
    text, so `01` stays `01` and the card is offered."""
    sql = (
        "INSERT INTO mixed_report WITH codes(code, name) AS (VALUES (1, '01'), (2, 'Other')) "
        "SELECT o.id, c.name FROM orders AS o JOIN codes AS c ON c.code = o.code;\n"
    )
    (question,) = _seed_questions(convert(sql))

    (seed,) = convert(sql, answers=_accept(question)).seeds

    assert seed.rows == (("1", "01"), ("2", "Other"))


def test_a_case_inside_a_cte_is_offered_and_joined_inside_the_cte() -> None:
    case = CASE_EXPR.format(else_part="ELSE 'Other' ")
    select = (
        f"WITH named AS (SELECT o.order_id, {case} AS region_name FROM orders AS o) "
        "SELECT n.order_id, n.region_name FROM named AS n"
    )
    sql = f"INSERT INTO region_report {select};\n"
    (question,) = _seed_questions(convert(sql))
    assert question.key == "assemble.seed.region_report.region_name"

    change = convert(sql, answers=_accept(question))

    _assert_same_rows(select, change)


def test_the_context_reads_the_seed_paths_and_the_seeds_of_the_project() -> None:
    guide = committed_context("guide_shop")

    assert guide.seed_paths == ("seeds",)
    assert guide.existing_seeds == ("country_codes",)
    assert context_for().existing_seeds == ()


@pytest.mark.parametrize("kind", ["values", "case"])
def test_an_accepted_seed_card_stays_in_the_group_of_its_model(kind: str) -> None:
    from dbtw.core.assemble.cards import cards_by_model

    sql = VALUES_SQL if kind == "values" else _case_sql()[1]
    (question,) = _seed_questions(convert(sql))

    change = convert(sql, answers=_accept(question))

    (model,) = change.models
    (answered,) = _seed_questions(change)
    assert answered.model == model.name
    groups = dict(cards_by_model(change))
    assert answered.key in [d.key for d in groups[model.name]]
    assert "" not in groups


def test_list_caution_names_each_list_and_speaks_of_them_in_the_plural() -> None:
    reuse, plain_reuse = list_caution(("a", "b"), None)
    copy, plain_copy = list_caution(("a", "b"), "stg_x")

    assert reuse == (
        "CAUTION: The step holds the fixed lists a and b, and seed cards offer them. "
        "If you accept, the step goes away, and those seed cards go away too."
    )
    assert plain_reuse.endswith("If you say yes here, those questions go away.")
    assert "The lists a and b are part of this step" in plain_reuse
    assert copy.endswith("the lists move to stg_x, and their seed cards ask again for stg_x.")
    assert plain_copy.endswith("those questions move to stg_x and ask again.")


def test_list_caution_is_empty_with_no_list() -> None:
    assert list_caution((), None) == ("", "")
    assert list_caution((), "stg_x") == ("", "")
