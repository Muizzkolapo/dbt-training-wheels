"""Questions grouped by the model they are about (spec 15.2.3, 15.2.5)."""

from tests.unit.assemble.helpers import FIXTURES, convert

from dbtw.core.assemble.cards import cards_by_model


def _script():
    return convert((FIXTURES / "sql" / "incremental_etl.sql").read_text())


def test_each_group_is_one_model_in_the_model_order_of_the_script():
    change = _script()
    groups = cards_by_model(change)
    names = [name for name, _ in groups]
    assert names == ["stg_dim_customers", "stg_events"]
    assert names == [m.name for m in change.models if m.name in names]


def test_the_merge_question_is_in_the_group_of_the_model_it_builds():
    groups = dict(cards_by_model(_script()))
    (merge,) = groups["stg_dim_customers"]
    assert merge.key.startswith("tier2.merge.")
    assert merge.subject is not None and merge.subject.table == "dim_customers"
    (append,) = groups["stg_events"]
    assert append.key.startswith("tier2.append.")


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


def test_no_questions_gives_no_groups():
    change = convert("CREATE TABLE t AS SELECT 1 AS a FROM raw.x;")
    assert cards_by_model(change) == ()


def test_the_folder_question_is_in_the_group_of_the_final_name_of_its_model():
    chain = (
        "INSERT INTO revenue_events SELECT order_id, amount FROM raw_orders;\n"
        "INSERT INTO revenue_daily SELECT order_id, amount FROM revenue_events;\n"
    )
    groups = dict(cards_by_model(convert(chain, project="three_layers")))
    folder = [d for d in groups["revenue_daily"] if d.key == "assemble.layer.revenue_daily"]
    assert [d.model for d in folder] == ["revenue_daily"]
