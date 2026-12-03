"""The old walk shows the clean-copy card through its existing question screen.

The card is one more tier-2 question. Its screen renders, an answer of the
kind `accept` is applied, and the session then holds the clean copy as a
model of its own.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from tests.unit.web.conftest import Walk

from dbtw.web import Session

# `raw.extra` is a raw table that jaffle_shop declares no source for and
# has no clean-up model of.
SCRIPT = (
    "CREATE TABLE paid AS SELECT o.id, x.note FROM main.raw_orders AS o "
    "JOIN raw.extra AS x ON x.id = o.id"
)
KEY = "assemble.clean_copy.paid.raw.extra"


def test_the_clean_copy_card_renders_and_accept_lifts_the_step(
    walk: Walk, sql_script: Callable[[str], Path]
) -> None:
    _app, client, session = walk(sql_script(SCRIPT))
    questions = [d.key for d in session.view().change.decisions if d.question]
    index = questions.index(KEY)

    page = client.get(f"/questions/{index}")

    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Make a clean copy of raw.extra?" in html
    assert "clean copy" in html

    answered = client.post("/answer", data={"key": KEY, "kind": "accept"})

    assert answered.status_code == 302
    models = {m.name: m for m in session.view().change.models}
    assert sorted(models) == ["paid", "stg_extra"]
    assert "{{ ref('stg_extra') }} AS x" in models["paid"].body
    assert client.get("/files").status_code == 200


LIFTED_KEY = "assemble.key.stg_extra"


def _question_index(session: Session, key: str) -> int:
    return [d.key for d in session.view().questions].index(key)


def test_the_key_card_of_an_accepted_clean_copy_can_be_answered_in_the_walk(
    walk: Walk, sql_script: Callable[[str], Path]
) -> None:
    """Ruling S4b-3: the key card of the clean copy exists only after the
    clean copy is accepted. The session resolves held answers to a fixpoint,
    so an answer to that card holds."""
    _app, client, session = walk(sql_script(SCRIPT))
    assert client.post("/answer", data={"key": KEY, "kind": "accept"}).status_code == 302
    card = session.view().questions[_question_index(session, LIFTED_KEY)]
    (yes,) = [o for o in card.options if o.kind == "key_yes"]
    assert yes.label == "Yes: id"

    answered = client.post("/answer", data={"key": LIFTED_KEY, "kind": yes.answer_id})

    assert answered.status_code == 302
    assert "refused" not in answered.headers["Location"]
    assert session.answers[LIFTED_KEY] == ("key_yes:id", ())
    page = client.get(f"/questions/{_question_index(session, LIFTED_KEY)}")
    assert page.status_code == 200
    assert "Chosen" in page.get_data(as_text=True)
    change = session.view().change
    assert sorted((t.model, t.column, t.test) for t in change.tests) == [
        ("stg_extra", "id", "not_null"),
        ("stg_extra", "id", "unique"),
    ]
    assert session.stale_answers() == ()


SEED_IN_CTE = (
    "CREATE TABLE paid AS WITH x AS (SELECT id, CASE kind WHEN 1 THEN 'one' WHEN 2 THEN 'two' "
    "WHEN 3 THEN 'three' WHEN 4 THEN 'four' WHEN 5 THEN 'five' END AS kind_name "
    "FROM raw.extra) SELECT o.id, x.kind_name FROM main.raw_orders AS o JOIN x ON x.id = o.id"
)
CTE_COPY = "assemble.clean_copy.paid.raw.extra"


def test_the_seed_card_inside_an_accepted_clean_copy_can_be_answered_in_the_walk(
    walk: Walk, sql_script: Callable[[str], Path]
) -> None:
    _app, client, session = walk(sql_script(SEED_IN_CTE))
    assert client.post("/answer", data={"key": CTE_COPY, "kind": "accept"}).status_code == 302
    (seed_key,) = [
        d.key for d in session.view().questions if d.key.startswith("assemble.seed.stg_extra.")
    ]

    answered = client.post("/answer", data={"key": seed_key, "kind": "accept"})

    assert answered.status_code == 302
    assert "refused" not in answered.headers["Location"]
    change = session.view().change
    assert [s.name for s in change.seeds] == ["stg_extra_kind_name"]
    assert client.get(f"/questions/{_question_index(session, seed_key)}").status_code == 200


def test_declining_the_clean_copy_makes_the_answer_to_its_key_card_stale(
    walk: Walk, sql_script: Callable[[str], Path]
) -> None:
    _app, client, session = walk(sql_script(SCRIPT))
    assert client.post("/answer", data={"key": KEY, "kind": "accept"}).status_code == 302
    assert (
        client.post("/answer", data={"key": LIFTED_KEY, "kind": "key_unknown"}).status_code == 302
    )

    declined = client.post("/answer", data={"key": KEY, "kind": "decline"})

    assert declined.status_code == 302
    assert session.stale_answers() == (LIFTED_KEY,)
    stranded = client.get("/")
    assert stranded.status_code == 409
    assert LIFTED_KEY in stranded.get_data(as_text=True)
    assert client.post("/stale").status_code == 302
    assert session.answers == {KEY: ("decline", ())}
    assert client.get("/").status_code == 200
