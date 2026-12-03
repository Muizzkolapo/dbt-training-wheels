"""Questions grouped by the model they are about (spec 15.2.3, 15.2.5)."""

from tests.unit.assemble.helpers import FIXTURES, convert

from dbtw.core.assemble.cards import cards_by_model


def _script():
    return convert((FIXTURES / "sql" / "incremental_etl.sql").read_text())


def test_each_group_is_one_model_in_the_model_order_of_the_script():
    change = _script()
    groups = cards_by_model(change)
    names = [name for name, _ in groups]
    # Every model has its key card, so every model has a group.
    assert names == ["stg_daily_totals", "stg_dim_customers", "stg_events"]
    assert names == [m.name for m in change.models if m.name in names]


def test_the_merge_question_is_in_the_group_of_the_model_it_builds():
    groups = dict(cards_by_model(_script()))
    merge, merge_key_card = groups["stg_dim_customers"]
    assert merge.key.startswith("tier2.merge.")
    assert merge.subject is not None and merge.subject.table == "dim_customers"
    assert merge_key_card.key == "assemble.key.dim_customers"
    append, append_key_card = groups["stg_events"]
    assert append.key.startswith("tier2.append.")
    assert append_key_card.key == "assemble.key.events"


def test_the_group_holds_only_tier_two_questions_and_no_other_decision():
    for _, decisions in cards_by_model(_script()):
        assert all(d.tier == 2 and d.question for d in decisions)


def test_a_question_that_is_about_no_model_goes_in_a_final_group_named_empty():
    # A script variable is a question about the script, not about one model.
    change = convert("SET @d = '2024-01-01';\nCREATE TABLE t AS SELECT * FROM raw.x WHERE a > @d;")
    groups = cards_by_model(change)
    assert groups[-1][0] == ""
    assert [d.key for d in groups[-1][1]] == ["assemble.variable.d"]
    assert all(name != "" for name, _ in groups[:-1])


def test_no_final_group_when_every_question_belongs_to_a_model():
    assert "" not in [name for name, _ in cards_by_model(_script())]


def test_no_model_gives_no_groups():
    # A script that builds no model asks no question: not even a key card.
    change = convert("UPDATE raw_people SET name = 'x';\n")
    assert change.models == ()
    assert cards_by_model(change) == ()


def test_a_model_with_no_other_question_has_only_its_key_card():
    change = convert("CREATE TABLE t AS SELECT 1 AS a FROM raw.x;")
    ((name, cards),) = cards_by_model(change)
    assert name == "stg_t"
    assert [d.key for d in cards] == ["assemble.key.t"]


def test_the_key_card_is_in_the_group_of_its_model():
    groups = dict(cards_by_model(_script()))
    for model, draft in (
        ("stg_daily_totals", "daily_totals"),
        ("stg_dim_customers", "dim_customers"),
        ("stg_events", "events"),
    ):
        (card,) = [d for d in groups[model] if d.key.startswith("assemble.key.")]
        assert card.key == f"assemble.key.{draft}"
        assert card.model == model


def test_the_folder_question_is_in_the_group_of_the_final_name_of_its_model():
    chain = (
        "INSERT INTO revenue_events SELECT order_id, amount FROM raw_orders;\n"
        "INSERT INTO revenue_daily SELECT order_id, amount FROM revenue_events;\n"
    )
    groups = dict(cards_by_model(convert(chain, project="three_layers")))
    folder = [d for d in groups["revenue_daily"] if d.key == "assemble.layer.revenue_daily"]
    assert [d.model for d in folder] == ["revenue_daily"]


_CLEAN_COPY_SQL = (
    "CREATE TABLE paid AS WITH p AS (SELECT order_id, paid FROM raw.payments) "
    "SELECT o.id, p.paid FROM raw.orders AS o JOIN p ON p.order_id = o.id;\n"
)

_SEED_SQL = (
    "INSERT INTO order_report WITH codes(code, name) AS (VALUES (1, 'Placed'), (2, 'Shipped')) "
    "SELECT o.id, c.name FROM orders AS o JOIN codes AS c ON c.code = o.code;\n"
)


def test_clean_copy_cards_are_in_the_group_of_their_model():
    change = convert(_CLEAN_COPY_SQL, project="guide_shop")
    groups = dict(cards_by_model(change))
    (model,) = [m.name for m in change.models]
    keys = [d.key for d in groups[model]]
    assert any(k.startswith("assemble.clean_copy.") for k in keys)
    assert "" not in groups


def test_a_seed_card_is_in_the_group_of_its_model():
    change = convert(_SEED_SQL)
    groups = dict(cards_by_model(change))
    (model,) = [m.name for m in change.models]
    assert [d.key for d in groups[model] if d.key.startswith("assemble.seed.")] == [
        "assemble.seed.order_report.codes"
    ]
    assert "" not in groups


def test_a_card_gets_the_final_name_when_the_team_prefix_renames_the_model():
    # nested_config prefixes the model of this folder with fct_, so the draft
    # order_totals becomes the model fct_order_totals.
    sql = (
        "CREATE TABLE order_totals AS SELECT o.id, sum(p.paid) AS paid FROM raw.orders AS o "
        "JOIN raw.payments AS p ON p.order_id = o.id GROUP BY o.id;\n"
    )
    change = convert(sql, project="nested_config")
    assert [m.name for m in change.models] == ["fct_order_totals"]
    cards = [d for d in change.decisions if d.key.startswith("assemble.clean_copy.")]
    assert cards
    assert {d.model for d in cards} == {"fct_order_totals"}
    groups = dict(cards_by_model(change))
    assert set(groups) == {"fct_order_totals"}


def test_the_key_card_gets_the_final_name_when_the_team_prefix_renames_the_model():
    # The same rename as above: the key card names the draft order_totals,
    # and shows under the model fct_order_totals.
    sql = (
        "CREATE TABLE order_totals AS SELECT o.id, sum(p.paid) AS paid FROM raw.orders AS o "
        "JOIN raw.payments AS p ON p.order_id = o.id GROUP BY o.id;\n"
    )
    change = convert(sql, project="nested_config")
    (card,) = [d for d in change.decisions if d.key.startswith("assemble.key.")]
    assert card.key == "assemble.key.order_totals"
    assert card.model == "fct_order_totals"
    groups = dict(cards_by_model(change))
    assert card in groups["fct_order_totals"]


def test_the_reuse_card_is_in_the_group_of_its_model():
    """three_layers' stg_orders reads raw.orders, so the step of order_totals
    that reads raw.orders asks the reuse card. It carries the model name."""
    change = convert(
        "CREATE TABLE order_totals AS WITH o AS (SELECT id, amount FROM raw.orders) "
        "SELECT c.name, SUM(o.amount) AS total FROM o JOIN raw.customers AS c "
        "ON c.id = o.id GROUP BY c.name",
        project="three_layers",
    )
    groups = dict(cards_by_model(change))
    (model,) = [m.name for m in change.models]
    keys = [d.key for d in groups[model]]
    assert "assemble.reuse.order_totals.raw.orders" in keys
    assert all(d.model == model for d in groups[model])
