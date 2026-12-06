"""The clean-copy card: "Make a clean copy of <table>?" (spec 6.8.5, 6.8.6, 16.2 page 6).

For each step of a model that reads a raw table which no team clean-up model
reads, the engine asks one tier-2 question. Decline is the default, and a
declined card leaves every file exactly as the engine wrote it before this
card existed. Accept moves the step into a clean-up model of its own: the
model goes to the team's clean-up folder (6.6.2), the raw table gets its
source declaration when the project has none, and the new model gets a .yml
entry with its name and nothing invented.
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path

import pytest
from tests.unit.assemble.helpers import context_for, convert

from dbtw.core.assemble import ProjectChange, assemble
from dbtw.core.assemble.assembler import UnknownAnswerError
from dbtw.core.emit import emit
from dbtw.core.ingest import classify_statements, ingest
from dbtw.core.passes import Answer, Decision, answer_for, run_passes

FIXTURES = Path(__file__).parents[2] / "fixtures"
SCRIPTS = [
    *sorted((FIXTURES / "sql").glob("*.sql")),
    *sorted((FIXTURES / "sql_steps").glob("*.sql")),
]
GOLDEN = FIXTURES / "golden" / "decline"
PROJECTS = ("guide_shop", "jaffle_shop")

CTE_STEPS = (FIXTURES / "sql_steps" / "cte_steps.sql").read_text(encoding="utf-8")
DIRECT_STEPS = (FIXTURES / "sql_steps" / "direct_steps.sql").read_text(encoding="utf-8")
MIXED_STEPS = (FIXTURES / "sql_steps" / "mixed_steps.sql").read_text(encoding="utf-8")


def _cards(change: ProjectChange) -> dict[str, Decision]:
    return {d.key: d for d in change.decisions if d.key.startswith("assemble.clean_copy.")}


def _files(change: ProjectChange, project: str) -> dict[str, str]:
    """Every file emit writes for `change`, except the report and the record of the write."""
    out = Path(tempfile.mkdtemp(prefix="dbtw-clean-copy-"))
    emit(change, context_for(project), out)
    return {
        path.relative_to(out).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(out.rglob("*"))
        if path.is_file() and path.name not in ("CONVERSION_REPORT.md", ".dbtw-written.json")
    }


def _accept(card: Decision) -> Answer:
    return answer_for(card, "accept")


def _change_of(
    script: Path, project: str, answers: dict[str, Answer] | None = None
) -> ProjectChange:
    ingested = ingest(script, None)
    state = run_passes(classify_statements(ingested), ingested.dialect)
    return assemble(state, context_for(project), answers=answers)


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.stem)
def test_decline_all_is_todays_output(script: Path, project: str) -> None:
    """Review Focus 2. The golden files under tests/fixtures/golden/decline/ were
    written by the engine at commit 0fb0b2c, before the break-down cards
    existed. With no answer, and with every break-down card declined (clean
    copy, reuse and seed: "decline"; key card: "I do not know"), every emitted
    file (models, .yml files, sources) is byte-identical to them. New questions
    in the decision list are allowed. The report is not compared, because it
    lists those questions.

    Two changes since then follow the team (persona round after S4): an end
    model of guide_shop goes to models/marts/marketing/, the folder that
    holds the team's end models, and a sources file that adds tables to a
    source of the team says so in its first lines. A model that groups the
    rows of one table is not a clean-up model (issue #101): daily_totals of
    incremental_etl is an end model, in the end folder of each project, which
    builds a table, so it has no config of its own."""
    golden_dir = GOLDEN / project / script.stem
    golden = {
        path.relative_to(golden_dir).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(golden_dir.rglob("*"))
        if path.is_file()
    }
    pristine = _change_of(script, project)
    declined = _decline_every_card(pristine)

    assert _files(pristine, project) == golden
    assert _files(_change_of(script, project, declined), project) == golden


_DECLINE_KINDS = ("clean_copy", "reuse", "seed")


def _decline_every_card(change: ProjectChange) -> dict[str, Answer]:
    """An answer of "decline" to each clean-copy, reuse and seed card, and an
    answer of "I do not know" to each key card."""
    answers: dict[str, Answer] = {}
    for decision in change.decisions:
        if not decision.question:
            continue
        kind = decision.key.split(".")[1] if decision.key.startswith("assemble.") else ""
        if kind in _DECLINE_KINDS:
            answers[decision.key] = answer_for(decision, "decline")
        elif kind == "key":
            answers[decision.key] = answer_for(decision, "key_unknown")
    return answers


def test_decline_all_answers_every_kind_of_break_down_card_that_the_scripts_ask() -> None:
    """Final review M3: the decline-all test answers each kind of card that
    the scripts ask, not the clean-copy cards alone. The scripts ask no seed
    card, so the seed branch is checked in test_seeds.py."""
    kinds = {
        key.split(".")[1]
        for project in PROJECTS
        for script in SCRIPTS
        for key in _decline_every_card(_change_of(script, project))
    }

    assert kinds == {"clean_copy", "reuse", "key"}


def test_the_step_scripts_ask_clean_copy_cards_so_decline_equality_is_not_vacuous() -> None:
    """jaffle_shop already has stg_orders and stg_payments. A clean copy of
    shop.orders would take the name stg_orders, and a second model of one
    name replaces the first. So no card is asked for those two tables there."""
    asked = {
        (project, script.stem): sorted(_cards(_change_of(script, project)))
        for project in PROJECTS
        for script in sorted((FIXTURES / "sql_steps").glob("*.sql"))
    }

    assert asked == {
        ("guide_shop", "cte_steps"): ["assemble.clean_copy.customer_revenue.shop.payments"],
        ("guide_shop", "direct_steps"): [
            "assemble.clean_copy.order_regions.raw.customers",
            "assemble.clean_copy.order_regions.raw.orders",
            "assemble.clean_copy.order_regions.raw.regions",
        ],
        ("guide_shop", "mixed_steps"): [
            "assemble.clean_copy.order_payments.finance.adjustments",
            "assemble.clean_copy.order_payments.finance.refunds",
        ],
        ("jaffle_shop", "cte_steps"): [],
        ("jaffle_shop", "direct_steps"): ["assemble.clean_copy.order_regions.raw.regions"],
        ("jaffle_shop", "mixed_steps"): [
            "assemble.clean_copy.order_payments.finance.adjustments",
            "assemble.clean_copy.order_payments.finance.refunds",
        ],
    }


def test_the_card_asks_one_tier_2_question_with_decline_as_the_default() -> None:
    card = _cards(convert(CTE_STEPS, project="guide_shop"))[
        "assemble.clean_copy.customer_revenue.shop.payments"
    ]

    assert card.tier == 2
    assert card.question == "Make a clean copy of shop.payments?"
    assert card.plain_question == "Make a clean copy of shop.payments?"
    assert [o.kind for o in card.options] == ["accept", "decline"]
    assert card.chosen == card.options[1].label
    assert card.subject is not None and card.subject.table == "shop.payments"
    assert card.action == "kept the read of shop.payments inside customer_revenue"
    assert "stg_shop__payments" in card.reason
    assert "models/staging/shop/" in card.reason
    # The table has no source declaration, so both registers say one is added.
    assert "source declaration" in card.reason
    assert "source declaration" in card.plain_reason
    assert "clean copy" in card.plain_reason
    assert "staging" not in card.plain_reason.lower()


def test_no_card_when_a_team_clean_up_model_already_reads_the_table() -> None:
    """guide_shop's stg_shop__orders reads the source shop.orders. Task 4 offers
    that model for reuse, so this card is not asked for shop.orders."""
    cards = _cards(convert(CTE_STEPS, project="guide_shop"))

    assert "assemble.clean_copy.customer_revenue.shop.orders" not in cards


def test_accepting_a_cte_step_writes_the_clean_up_model_its_yml_and_its_source() -> None:
    """Review Focus 3: the raw table shop.payments has no source declaration."""
    key = "assemble.clean_copy.customer_revenue.shop.payments"
    card = _cards(convert(CTE_STEPS, project="guide_shop"))[key]

    accepted = convert(CTE_STEPS, project="guide_shop", answers={key: _accept(card)})
    files = _files(accepted, "guide_shop")

    assert sorted(files) == [
        "models/marts/marketing/customer_revenue.sql",
        "models/staging/shop/_shop__models.yml",
        "models/staging/shop/sources.yml",
        "models/staging/shop/stg_shop__payments.sql",
    ]
    assert files["models/staging/shop/stg_shop__payments.sql"] == (
        "SELECT\n  order_id,\n  paid_amount\nFROM {{ source('shop', 'payments') }}\n"
    )
    # The team describes its staging models in one file, so the entry of the
    # clean copy goes at the end of that file (issue #102).
    team_file = FIXTURES / "projects/guide_shop/models/staging/shop/_shop__models.yml"
    team = team_file.read_text("utf-8")
    assert files["models/staging/shop/_shop__models.yml"] == team + (
        "  - name: stg_shop__payments\n"
        "    description: A clean copy of the raw table shop.payments.\n"
    )
    assert "  - name: payments" in files["models/staging/shop/sources.yml"]
    parent = files["models/marts/marketing/customer_revenue.sql"]
    assert "payments AS (" not in parent
    assert "JOIN {{ ref('stg_shop__payments') }} AS p" in parent
    assert "{{ source('shop', 'orders') }}" in parent
    (answered,) = [d for d in accepted.decisions if d.key == key]
    assert answered.chosen == card.options[0].label
    assert answered.action == (
        "made stg_shop__payments, a clean copy of shop.payments, and customer_revenue reads it"
    )


def test_accepting_a_direct_read_selects_the_columns_the_model_uses() -> None:
    key = "assemble.clean_copy.order_regions.raw.regions"
    card = _cards(convert(DIRECT_STEPS, project="guide_shop"))[key]

    accepted = convert(DIRECT_STEPS, project="guide_shop", answers={key: _accept(card)})
    files = _files(accepted, "guide_shop")

    assert files["models/staging/raw/stg_raw__regions.sql"] == (
        "SELECT\n  region_name,\n  code\nFROM {{ source('raw', 'regions') }}\n"
    )
    assert files["models/staging/raw/stg_raw__regions.yml"] == (
        "version: 2\nmodels:\n  - name: stg_raw__regions\n"
        "    description: A clean copy of the raw table raw.regions.\n"
    )
    assert (
        "JOIN {{ ref('stg_raw__regions') }} AS r"
        in files["models/marts/marketing/order_regions.sql"]
    )
    assert "region_name, code" in card.reason


def test_a_subquery_that_reads_the_same_table_reads_the_clean_copy_too() -> None:
    """Issue #98: `WHERE season = (SELECT MAX(season) FROM raw.nba_elo)` kept source()."""
    sql = DIRECT_STEPS.replace(
        "WHERE o.amount > 0;",
        "WHERE o.amount > 0 AND r.code = (SELECT MAX(x.code) FROM raw.regions AS x);",
    )
    key = "assemble.clean_copy.order_regions.raw.regions"
    card = _cards(convert(sql, project="guide_shop"))[key]

    accepted = convert(sql, project="guide_shop", answers={key: _accept(card)})
    files = _files(accepted, "guide_shop")

    # The subquery's columns are not columns of r, so the copy keeps them all.
    assert files["models/staging/raw/stg_raw__regions.sql"] == (
        "SELECT\n  *\nFROM {{ source('raw', 'regions') }}\n"
    )
    parent = files["models/marts/marketing/order_regions.sql"]
    assert "source('raw', 'regions')" not in parent, parent
    assert "JOIN {{ ref('stg_raw__regions') }} AS r" in parent
    assert "FROM {{ ref('stg_raw__regions') }} AS x" in parent


def test_a_direct_clean_copy_keeps_the_key_that_the_team_tests() -> None:
    """nba-monte-carlo (issue #98): the clean copy selected only the columns
    that the model uses, so it dropped the key of the table. The key card of
    the clean copy then could not offer it."""
    base = context_for("guide_shop")
    (customers,) = [s for s in base.existing_sources if s.table == "customers"]
    regions = dataclasses.replace(
        customers, source_name="raw", table="regions", schema="raw", identifier="regions"
    )
    ctx = dataclasses.replace(
        base,
        existing_sources=(*base.existing_sources, regions),
        source_keys=(("raw", "regions", "region_id"),),
    )
    key = "assemble.clean_copy.order_regions.raw.regions"
    card = _cards(convert(DIRECT_STEPS, context=ctx))[key]
    accepted = convert(DIRECT_STEPS, context=ctx, answers={key: _accept(card)})
    (copy,) = [m for m in accepted.models if not m.source_indices]
    assert copy.body.startswith("SELECT\n  region_id,\n  region_name,\n  code\nFROM")
    (key_card,) = [d for d in accepted.decisions if d.key == f"assemble.key.{copy.name}"]
    assert key_card.question == "Is region_id the key?"


def test_accepting_a_direct_read_of_star_selects_every_column_and_says_so() -> None:
    key = "assemble.clean_copy.order_payments.finance.adjustments"
    card = _cards(convert(MIXED_STEPS, project="jaffle_shop"))[key]

    accepted = convert(MIXED_STEPS, project="jaffle_shop", answers={key: _accept(card)})
    files = _files(accepted, "jaffle_shop")

    assert files["models/staging/stg_adjustments.sql"] == (
        "SELECT\n  *\nFROM {{ source('finance', 'adjustments') }}\n"
    )
    assert "every column" in card.reason
    assert "LEFT JOIN {{ ref('stg_adjustments') }} AS x" in files["models/order_payments.sql"]


def test_accepting_every_card_of_a_script_lifts_each_step() -> None:
    pristine = convert(DIRECT_STEPS, project="guide_shop")
    answers = {key: _accept(card) for key, card in _cards(pristine).items()}

    files = _files(convert(DIRECT_STEPS, project="guide_shop", answers=answers), "guide_shop")

    assert sorted(path for path in files if path.endswith(".sql")) == [
        "models/marts/marketing/order_regions.sql",
        "models/staging/raw/stg_raw__customers.sql",
        "models/staging/raw/stg_raw__orders.sql",
        "models/staging/raw/stg_raw__regions.sql",
    ]
    parent = files["models/marts/marketing/order_regions.sql"]
    assert "source(" not in parent
    assert parent.count("ref(") == 3


def test_a_table_with_a_declaration_but_no_clean_up_gets_no_new_declaration() -> None:
    ctx = context_for("jaffle_shop")
    ctx = dataclasses.replace(
        ctx, existing_models=tuple(m for m in ctx.existing_models if m.name != "stg_payments")
    )
    sql = (
        "CREATE TABLE paid AS SELECT o.id, p.amount FROM raw.orders AS o "
        "JOIN main.raw_payments AS p ON p.order_id = o.id"
    )
    key = "assemble.clean_copy.paid.main.raw_payments"
    card = _cards(convert(sql, context=ctx))[key]

    assert "source declaration" not in card.reason
    assert "source declaration" not in card.plain_reason

    accepted = convert(sql, context=ctx, answers={key: _accept(card)})
    (stg,) = [m for m in accepted.models if m.name == "stg_raw_payments"]
    assert "{{ source('jaffle_shop', 'raw_payments') }}" in stg.body
    assert [(s.source_name, s.table) for s in accepted.sources] == [("raw", "orders")]


def test_an_answer_the_card_does_not_offer_is_refused() -> None:
    key = "assemble.clean_copy.customer_revenue.shop.payments"

    with pytest.raises(UnknownAnswerError, match="does not offer"):
        convert(CTE_STEPS, project="guide_shop", answers={key: Answer(label="maybe")})


def test_a_draft_reading_a_project_model_is_not_placed_as_clean_up() -> None:
    """The S4a follow-up. A model that reads a model of the project is a middle
    or end model by the rule of 6.6.1, never a clean-up model."""
    jaffle = convert("CREATE TABLE order_ids AS SELECT order_id FROM stg_orders")
    guide = convert(
        "CREATE TABLE order_ids AS SELECT order_id FROM stg_shop__orders", project="guide_shop"
    )

    assert [m.path for m in jaffle.models] == ["models/order_ids.sql"]
    assert [m.path for m in guide.models] == ["models/marts/marketing/order_ids.sql"]


TWO_STEPS_ONE_TABLE = (
    "CREATE TABLE paid_a AS WITH p AS (SELECT order_id, paid FROM raw.payments) "
    "SELECT o.id, p.paid FROM raw.orders AS o JOIN p ON p.order_id = o.id;\n"
    "CREATE TABLE paid_b AS WITH q AS (SELECT order_id, paid FROM raw.payments) "
    "SELECT c.id, q.paid FROM raw.customers AS c JOIN q ON q.order_id = c.id;\n"
)
NAME_TAKEN = (
    "CREATE TABLE stg_raw__payments AS SELECT 1 AS one;\n"
    "CREATE TABLE paid AS WITH p AS (SELECT order_id, paid FROM raw.payments) "
    "SELECT o.id, p.paid FROM raw.orders AS o JOIN p ON p.order_id = o.id;\n"
)


def _not_offered(change: ProjectChange) -> dict[str, Decision]:
    return {
        d.key: d for d in change.decisions if d.key.startswith("assemble.clean_copy_not_offered.")
    }


def test_a_table_that_two_steps_read_gets_a_record_and_no_card() -> None:
    from tests.unit.passes.test_plain_register import JARGON

    change = convert(TWO_STEPS_ONE_TABLE, project="guide_shop")

    assert not [k for k in _cards(change) if k.endswith(".raw.payments")]
    records = _not_offered(change)
    assert sorted(records) == [
        "assemble.clean_copy_not_offered.paid_a.raw.payments",
        "assemble.clean_copy_not_offered.paid_b.raw.payments",
    ]
    record = records["assemble.clean_copy_not_offered.paid_a.raw.payments"]
    assert record.tier == 1
    assert record.question == ""
    assert "2 steps" in record.reason
    assert "raw.payments" in record.reason
    assert "raw.payments" in record.plain_reason
    assert record.plain_reason != record.reason
    assert [t for t in JARGON if t in record.plain_reason.lower()] == []


def test_a_clean_copy_whose_name_is_taken_gets_a_record_and_no_card() -> None:
    from tests.unit.passes.test_plain_register import JARGON

    change = convert(NAME_TAKEN, project="guide_shop")

    assert "assemble.clean_copy.paid.raw.payments" not in _cards(change)
    record = _not_offered(change)["assemble.clean_copy_not_offered.paid.raw.payments"]
    assert record.tier == 1
    assert "stg_raw__payments" in record.reason
    assert "stg_raw__payments" in record.plain_reason
    assert "already has that name" in record.reason
    assert [t for t in JARGON if t in record.plain_reason.lower()] == []


@pytest.mark.parametrize("table", ['"my table"', '"a/b"', '"' + "b" * 120 + '"'])
def test_a_clean_copy_whose_name_cannot_be_a_model_name_gets_a_record_and_no_card(
    table: str,
) -> None:
    """The clean copy of a raw table is a model named after the table. A table
    name with a space, a slash, or more than `MODEL_NAME_MAX` characters makes
    a name that dbt cannot use, or a file in another folder. The step stays
    in its model, which reads the raw table."""
    from tests.unit.passes.test_plain_register import JARGON

    sql = (
        "CREATE TABLE paid AS WITH p AS (SELECT order_id, paid FROM "
        f"raw.{table}) SELECT o.id, p.paid FROM raw.orders AS o JOIN p ON p.order_id = o.id;\n"
    )
    name = table.strip('"')
    change = convert(sql, project="guide_shop")

    assert not [k for k in _cards(change) if k.endswith(f".raw.{name}")]
    record = _not_offered(change)[f"assemble.clean_copy_not_offered.paid.raw.{name}"]
    assert record.tier == 1
    # guide_shop names its clean-ups <prefix><source>__<table>.
    assert f"stg_raw__{name}" in record.reason
    assert "cannot be the name of a dbt model" in record.reason
    assert f"stg_raw__{name}" in record.plain_reason
    assert [t for t in JARGON if t in record.plain_reason.lower()] == []
    assert [m.name for m in change.models] == ["paid"]


def test_an_offered_card_has_no_not_offered_record() -> None:
    change = convert(CTE_STEPS, project="guide_shop")

    assert "assemble.clean_copy.customer_revenue.shop.payments" in _cards(change)
    assert _not_offered(change) == {}


def test_two_steps_of_one_model_that_read_one_table_get_one_record() -> None:
    """Wave-2 review Minor 1: two CTEs of one model read raw.regions. The
    record of that table is written once, as `_reuses` writes its record."""
    sql = (
        "CREATE TABLE t2 AS WITH a AS (SELECT id FROM raw.regions), "
        "b AS (SELECT id, name FROM raw.regions) "
        "SELECT a.id, b.name FROM a JOIN b ON a.id = b.id"
    )
    change = convert(sql, project="jaffle_shop")

    keys = [d.key for d in change.decisions]
    assert keys.count("assemble.clean_copy_not_offered.t2.raw.regions") == 1
    assert sorted({k for k in keys if keys.count(k) > 1}) == []
    record = _not_offered(change)["assemble.clean_copy_not_offered.t2.raw.regions"]
    assert record.action == "offered no clean copy of raw.regions in t2: 2 steps read it"


# -- A fixed list inside the step (S4b follow-up) ---------------------------
#
# An accepted clean copy of a CTE step moves the step to a new model. A CASE
# list in the step moves with it, so its seed card asks again under the new
# model, and a held answer to the old card goes stale. The clean-copy card
# says so with a CAUTION before the person accepts.

_KINDS = (
    "CASE kind WHEN 1 THEN 'one' WHEN 2 THEN 'two' WHEN 3 THEN 'three' "
    "WHEN 4 THEN 'four' WHEN 5 THEN 'five' END AS kind_name"
)
LIST_IN_CTE = (
    f"CREATE TABLE paid AS WITH x AS (SELECT id, {_KINDS} FROM raw.extra) "
    "SELECT o.id, x.kind_name FROM main.raw_orders AS o JOIN x ON x.id = o.id"
)
LIST_IN_MAIN = (
    f"CREATE TABLE paid AS SELECT o.id, x.note, {_KINDS} FROM main.raw_orders AS o "
    "JOIN raw.extra AS x ON x.id = o.id"
)
EXTRA_KEY = "assemble.clean_copy.paid.raw.extra"
PAID_SEED = "assemble.seed.paid.kind_name"


def test_the_clean_copy_card_warns_that_the_seed_card_of_a_list_in_the_step_moves() -> None:
    change = convert(LIST_IN_CTE)
    card = _cards(change)[EXTRA_KEY]
    assert PAID_SEED in {d.key for d in change.decisions}

    assert "CAUTION: The step holds the fixed list kind_name" in card.reason
    assert "its seed card asks again for stg_extra" in card.reason
    assert "CAUTION: The list kind_name is part of this step" in card.plain_reason
    assert "that question moves to stg_extra" in card.plain_reason


def test_an_accepted_clean_copy_moves_the_seed_card_that_its_caution_names() -> None:
    card = _cards(convert(LIST_IN_CTE))[EXTRA_KEY]
    accept = answer_for(card, "accept")

    keys = {d.key for d in convert(LIST_IN_CTE, answers={EXTRA_KEY: accept}).decisions}

    assert PAID_SEED not in keys
    assert "assemble.seed.stg_extra.kind_name" in keys


def test_a_list_in_the_main_select_of_a_direct_clean_copy_gets_no_list_caution() -> None:
    change = convert(LIST_IN_MAIN)
    card = _cards(change)[EXTRA_KEY]
    assert PAID_SEED in {d.key for d in change.decisions}

    assert "fixed list" not in card.reason
    keys = {
        d.key
        for d in convert(LIST_IN_MAIN, answers={EXTRA_KEY: answer_for(card, "accept")}).decisions
    }
    assert PAID_SEED in keys


@pytest.mark.parametrize("project", ["with_sources", "core_platform", "team_folder_names"])
def test_a_clean_copy_never_has_the_name_of_the_raw_table_that_it_reads(project: str) -> None:
    """Issue #99. Where the raw tables and the models share one schema, a model
    named `payments` that reads the table `payments` replaces that table in
    production with a view that reads itself. With no naming rule of the team,
    the clean copy takes dbt's staging prefix."""
    first = _change_of(FIXTURES / "sql_steps" / "cte_steps.sql", project)
    answers = {key: _accept(card) for key, card in _cards(first).items()}
    change = _change_of(FIXTURES / "sql_steps" / "cte_steps.sql", project, answers)
    names = {model.name for model in change.models}
    assert "payments" not in names and "orders" not in names
    assert "stg_payments" in names
