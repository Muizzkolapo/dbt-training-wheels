"""The old walk shows the reuse card, and a held reuse answer can go stale.

The card is one more tier-2 question, so it renders through the existing
question screen. When the team deletes the model that an answer chose, the
next parse asks no reuse question. The held answer is then stale (Review
Focus 6): the walk names it, and the server does not fail.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.contexts import PROJECTS, edited_map
from tests.fake_dbt import FakeDbt
from tests.unit.web.page import read

from dbtw.core.assemble import UnknownAnswerError
from dbtw.web import Session, Source

# three_layers: stg_orders reads the source raw.orders and returns id,
# customer_id and amount. raw.customers has no source and no team model.
SCRIPT = (
    "CREATE TABLE order_totals AS "
    "WITH o AS (SELECT id, customer_id, amount FROM raw.orders) "
    "SELECT c.name, SUM(o.amount) AS total "
    "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name"
)
KEY = "assemble.reuse.order_totals.raw.orders"


def test_a_held_reuse_answer_whose_team_model_is_gone_is_stale(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], fake_dbt: FakeDbt
) -> None:
    from dbtw.web.app import create_app

    project = tmp_path_factory.mktemp("proj") / "three_layers"
    shutil.copytree(PROJECTS / "three_layers", project)
    out = tmp_path_factory.mktemp("walk") / "dbtw-out"
    session = Session(project=project, sql=sql_script(SCRIPT))
    app = create_app(Source(project=project, out=out, session=session))
    app.testing = True
    client = app.test_client()
    questions = [d.key for d in session.view().change.decisions if d.question]

    page = client.get(f"/questions/{questions.index(KEY)}")
    assert page.status_code == 200
    assert "Use your team&#39;s stg_orders?" in page.get_data(as_text=True)

    answered = client.post("/answer", data={"key": KEY, "kind": "accept:stg_orders"})
    assert answered.status_code == 302
    (model,) = [m for m in session.view().change.models if m.name == "order_totals"]
    assert "{{ ref('stg_orders') }} AS o" in model.body

    (project / "models" / "staging" / "stg_orders.sql").unlink()
    fake_dbt.maps[project] = edited_map(
        project,
        "three_layers",
        models={
            "models/intermediate/int_orders_joined.sql": None,
            "models/marts/fct_orders.sql": None,
        },
        sources=[("models/staging/sources.yml", "raw", "orders")],
        reads={"fct_orders": ["int_orders_joined"]},
    )

    stranded = client.get("/")
    assert stranded.status_code == 409
    text = read(stranded.get_data(as_text=True)).text
    assert "Answers with no question" in text
    assert KEY in text

    assert client.post("/stale").status_code == 302
    assert session.answers == {}
    assert client.get("/").status_code == 200


DIRECT = (
    "CREATE TABLE order_names AS "
    "SELECT o.id, o.amount, c.name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id"
)
DIRECT_REUSE = "assemble.reuse.order_names.raw.orders"
DIRECT_CARD = "assemble.key.order_names"


@pytest.mark.parametrize("first", ["reuse", "key"])
def test_a_reuse_answer_and_a_key_yes_hold_together_in_either_order(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], first: str
) -> None:
    """The session resolves held answers to a fixpoint (ruling S4b-3). The
    reuse answer does not change the key that the held Yes confirms, so
    neither answer goes stale, whichever comes first."""
    project = tmp_path_factory.mktemp("proj") / "three_layers"
    shutil.copytree(PROJECTS / "three_layers", project)
    session = Session(project=project, sql=sql_script(DIRECT))
    answers = [(DIRECT_REUSE, "accept:stg_orders"), (DIRECT_CARD, "key_yes:id")]
    for key, kind in answers if first == "reuse" else reversed(answers):
        session.answer(key, kind)

    assert session.stale_answers() == ()
    change = session.current()
    (model,) = [m for m in change.models if m.name == "order_names"]
    assert "{{ ref('stg_orders') }}" in model.body
    assert [(t.column, t.test) for t in change.tests] == [("id", "unique"), ("id", "not_null")]


# The step selects `*` and the model selects `o.*`: with no answer, the key
# card proposes no key, and stg_orders (id, customer_id, amount) is offered.
STAR_INSERT = (
    "INSERT INTO order_facts WITH o AS (SELECT * FROM raw.orders) "
    "SELECT o.*, c.name FROM o JOIN raw.customers AS c ON c.id = o.customer_id;\n"
)
STAR_REUSE = "assemble.reuse.order_facts.raw.orders"


def _three_layers_session(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], sql: str
) -> Session:
    project = tmp_path_factory.mktemp("proj") / "three_layers"
    shutil.copytree(PROJECTS / "three_layers", project)
    return Session(project=project, sql=sql_script(sql))


def _merge_question(session: Session) -> str:
    (key,) = [
        d.key
        for d in session.questions()
        if not d.key.startswith("assemble.") and d.key.startswith("tier2.append.")
    ]
    return key


def test_a_merge_answer_after_a_reuse_that_removes_its_key_makes_the_reuse_stale(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path]
) -> None:
    """Wave-2 review I2, reuse first. The merge answer gives the key
    order_ref, and stg_orders does not return it. The held reuse is stale,
    and the reason names the two questions."""
    session = _three_layers_session(tmp_path_factory, sql_script, STAR_INSERT)
    session.answer(STAR_REUSE, "accept:stg_orders")
    merge = _merge_question(session)

    session.answer(merge, "merge", ("order_ref",))

    assert session.stale_answers() == (STAR_REUSE,)
    with pytest.raises(UnknownAnswerError) as refusal:
        session.current()
    reason = str(refusal.value)
    assert STAR_REUSE in reason
    assert merge in reason
    assert "order_ref" in reason
    assert session.drop_stale_answers() == (STAR_REUSE,)
    (model,) = session.current().models
    assert model.unique_key == ("order_ref",)
    assert "raw" in model.body and "stg_orders" not in model.body


def test_a_reuse_after_a_merge_answer_that_removes_its_key_is_not_offered(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path]
) -> None:
    """Wave-2 review I2, merge first: the card offers no reuse, and an
    answer that chooses it is refused and not held."""
    session = _three_layers_session(tmp_path_factory, sql_script, STAR_INSERT)
    session.answer(_merge_question(session), "merge", ("order_ref",))
    (card,) = [d for d in session.questions() if d.key == STAR_REUSE]
    assert [o.kind for o in card.options] == ["decline"]

    with pytest.raises(UnknownAnswerError):
        session.answer(STAR_REUSE, "accept:stg_orders")

    assert STAR_REUSE not in session.answers
    assert session.stale_answers() == ()


CHANGE_IT = (
    "CREATE TABLE order_refs AS SELECT o.order_ref, o.amount, c.name FROM raw.orders AS o "
    "JOIN raw.customers AS c ON c.id = o.customer_id;\n"
)
CHANGE_IT_REUSE = "assemble.reuse.order_refs.raw.orders"
CHANGE_IT_KEY = "assemble.key.order_refs"
JINJA_TEAM = (
    "select {{ dbt_utils.star(source('raw', 'orders')) }} from {{ source('raw', 'orders') }}\n"
)


def _jinja_team_session(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], fake_dbt: FakeDbt
) -> Session:
    import json

    from tests.fake_dbt import committed_manifest

    project = tmp_path_factory.mktemp("proj") / "three_layers"
    shutil.copytree(PROJECTS / "three_layers", project)
    (project / "models/staging/stg_orders.sql").write_text(JINJA_TEAM)
    committed = committed_manifest(project)
    assert committed is not None
    manifest = json.loads(committed.read_text())
    for node in manifest["nodes"].values():
        if node.get("name") == "stg_orders":
            node["raw_code"] = JINJA_TEAM
            node["columns"] = {}
    path = project.parent / "jinja_team.json"
    path.write_text(json.dumps(manifest))
    fake_dbt.maps[project] = path
    return Session(project=project, sql=sql_script(CHANGE_IT))


def test_a_change_it_answer_after_a_reuse_that_removes_its_key_makes_the_reuse_stale(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], fake_dbt: FakeDbt
) -> None:
    """Final review M2, reuse first: "Change it" to order_ref gives a key that
    the tool cannot find in stg_orders. The reuse is stale, and the reason
    names the two questions."""
    session = _jinja_team_session(tmp_path_factory, sql_script, fake_dbt)
    session.answer(CHANGE_IT_REUSE, "accept:stg_orders")

    session.answer(CHANGE_IT_KEY, "key_change", ("order_ref",))

    assert session.stale_answers() == (CHANGE_IT_REUSE,)
    with pytest.raises(UnknownAnswerError) as refusal:
        session.current()
    assert CHANGE_IT_KEY in str(refusal.value)
    assert CHANGE_IT_REUSE in str(refusal.value)


def test_a_reuse_after_a_change_it_answer_that_it_removes_is_not_offered(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], fake_dbt: FakeDbt
) -> None:
    session = _jinja_team_session(tmp_path_factory, sql_script, fake_dbt)
    session.answer(CHANGE_IT_KEY, "key_change", ("order_ref",))
    (card,) = [d for d in session.questions() if d.key == CHANGE_IT_REUSE]
    assert [o.kind for o in card.options] == ["decline"]

    with pytest.raises(UnknownAnswerError):
        session.answer(CHANGE_IT_REUSE, "accept:stg_orders")

    assert CHANGE_IT_REUSE not in session.answers
