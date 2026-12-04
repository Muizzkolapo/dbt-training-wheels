"""A clean-copy card in a `Session`: the fixpoint and its stale answers.

An accepted clean copy is a model with its own key card, and a seed card can
sit inside the step that it lifts. Those questions exist only after the clean
copy is accepted, so the session resolves held answers to a fixpoint (ruling
S4b-3). A declined clean copy removes them, and an answer held to one of them
is then stale, with a reason that names the answer that removed it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from dbtw.core.assemble import UnknownAnswerError
from dbtw.web import Session

# `raw.extra` is a raw table that jaffle_shop declares no source for and
# has no clean-up model of.
SCRIPT = (
    "CREATE TABLE paid AS SELECT o.id, x.note FROM main.raw_orders AS o "
    "JOIN raw.extra AS x ON x.id = o.id"
)
KEY = "assemble.clean_copy.paid.raw.extra"
LIFTED_KEY = "assemble.key.stg_extra"

SEED_IN_CTE = (
    "CREATE TABLE paid AS WITH x AS (SELECT id, CASE kind WHEN 1 THEN 'one' WHEN 2 THEN 'two' "
    "WHEN 3 THEN 'three' WHEN 4 THEN 'four' WHEN 5 THEN 'five' END AS kind_name "
    "FROM raw.extra) SELECT o.id, x.kind_name FROM main.raw_orders AS o JOIN x ON x.id = o.id"
)
CTE_COPY = "assemble.clean_copy.paid.raw.extra"


def _accepted(project_dir: Path, sql: Path) -> Session:
    session = Session(project=project_dir, sql=sql)
    session.answer(KEY, "accept")
    return session


def test_the_key_card_of_an_accepted_clean_copy_can_be_answered(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    session = _accepted(project_dir, sql_script(SCRIPT))
    models = {m.name: m for m in session.view().change.models}
    assert sorted(models) == ["paid", "stg_extra"]
    assert "{{ ref('stg_extra') }} AS x" in models["paid"].body
    (card,) = [d for d in session.view().questions if d.key == LIFTED_KEY]
    # Nothing shows the grain of raw.extra, so the card proposes no key.
    assert [o.kind for o in card.options] == ["key_change", "key_unknown"]

    session.answer(LIFTED_KEY, "key_change", ("id",))

    assert session.answers[LIFTED_KEY] == ("key_change", ("id",))
    assert sorted((t.model, t.column, t.test) for t in session.current().tests) == [
        ("stg_extra", "id", "not_null"),
        ("stg_extra", "id", "unique"),
    ]
    assert session.stale_answers() == ()


def test_the_seed_card_inside_an_accepted_clean_copy_can_be_answered(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    session = Session(project=project_dir, sql=sql_script(SEED_IN_CTE))
    assert not [d for d in session.view().questions if d.key.startswith("assemble.seed.stg_extra.")]
    session.answer(CTE_COPY, "accept")
    (seed_key,) = [
        d.key for d in session.view().questions if d.key.startswith("assemble.seed.stg_extra.")
    ]

    session.answer(seed_key, "accept")

    assert [s.name for s in session.current().seeds] == ["stg_extra_kind_name"]
    assert session.stale_answers() == ()


def test_declining_the_clean_copy_makes_the_answer_to_its_key_card_stale(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    session = _accepted(project_dir, sql_script(SCRIPT))
    session.answer(LIFTED_KEY, "key_unknown")

    session.answer(KEY, "decline")

    assert session.stale_answers() == (LIFTED_KEY,)
    with pytest.raises(UnknownAnswerError) as refusal:
        session.current()
    reason = str(refusal.value)
    # The reason names the answer that removed the question, not the SQL.
    assert f"The answer to {KEY} removed this question" in reason
    assert "same SQL at the same path" not in reason
    assert session.drop_stale_answers() == (LIFTED_KEY,)
    assert session.answers == {KEY: ("decline", ())}
    assert [m.name for m in session.current().models] == ["paid"]


def test_the_stale_reason_for_a_key_no_run_issued_names_the_sql(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """The old text stays for its real case: a held key that no run of this
    SQL issues, and that no answer removed."""
    session = Session(project=project_dir, sql=sql_script(SCRIPT))
    session.answers["assemble.key.stg_gone"] = ("key_unknown", ())

    with pytest.raises(UnknownAnswerError) as refusal:
        session.current()

    reason = str(refusal.value)
    assert "A key is valid only for a run that read the same SQL at the same path" in reason
    assert "removed this question" not in reason
