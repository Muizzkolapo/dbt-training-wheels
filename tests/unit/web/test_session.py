"""One conversation's conversion, held by a Session.

The session's whole job is to keep answers usable across runs. Every test
here is about one of the three ways that breaks: recording prose the engine
rewrites, resolving an answer against the run that was displayed rather than
the run the engine validates against, and letting the source file move so the
keys stop matching.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.contexts import edited_map
from tests.fake_dbt import FakeDbt
from tests.unit.web.helpers import (
    NO_QUESTIONS,
    ONE_APPEND_ELSEWHERE,
    ONE_MERGE,
    VARIABLE_AND_APPEND,
    not_key_cards,
)

from dbtw.core.assemble import UnknownAnswerError
from dbtw.core.passes import SchemaTest
from dbtw.web.state import Session


def _reassign(obj: object, field: str, value: object) -> None:
    """Rebind one field, dynamically.

    Written as a call rather than `session.sql = ...` because that line is a
    type error as well as a runtime one, and a type-checker suppression on it
    would be the only one in the tree. The name arrives as a variable, so
    nothing here knows it is a constant.
    """
    setattr(obj, field, value)


def test_an_answer_can_be_given_again_after_the_engine_rewrote_the_labels(
    project_dir: Path, sql_file: Path
) -> None:
    """The label a Decision offers changes once an answer is applied: the
    pristine question offers "merge on a unique key, checked on every run"
    and the Decision rebuilt from that answer offers "merge on order_id,
    checked on every run" for the same choice. A session that recorded the
    label, or that resolved a kind against the Decision it displayed rather
    than the pristine one, refuses every answer after the first.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    (question,) = not_key_cards(session.view().questions)
    pristine_labels = {option.kind: option.label for option in question.options}

    session.answer(question.key, "merge_checked", ("order_id",))
    first = session.current()

    # The answer reached the model, so "the second answer matched the first"
    # below is not two runs of an ignored answer agreeing with each other.
    (model,) = first.models
    assert model.incremental_strategy == "merge"
    assert model.unique_key == ("order_id",)
    assert first.tests == (SchemaTest(model=model.name, column="order_id", test="unique"),)

    (rebuilt,) = [d for d in first.decisions if d.key == question.key]
    rebuilt_labels = {option.kind: option.label for option in rebuilt.options}
    # The trap: one answer, two spellings, and the rebuilt one is what a
    # screen has in front of it when the user answers a second time.
    assert rebuilt_labels["merge_checked"] != pristine_labels["merge_checked"]
    assert rebuilt.chosen == rebuilt_labels["merge_checked"]

    (kind,) = [option.kind for option in rebuilt.options if option.label == rebuilt.chosen]
    session.answer(question.key, kind, ("order_id",))
    second = session.current()

    assert second.models == first.models
    assert second.tests == first.tests
    assert session.answers == {question.key: ("merge_checked", ("order_id",))}


def test_the_question_keys_do_not_move_between_runs(project_dir: Path, sql_file: Path) -> None:
    """Tier-2 keys embed the source file's path (spec 11.7). A session that
    copied its input somewhere fresh per run would hand out a key the next
    run has never heard of, and every answer held against it is refused.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})

    # Exact, not "contains the path": the key has to name the file the user
    # gave, at the index the pipeline read it at.
    expected = f"tier2.append.{sql_file.name}:0"
    assert {d.key for d in not_key_cards(session.view().questions)} == {expected}
    assert {d.key for d in not_key_cards(session.view().questions)} == {expected}

    session.answer(expected, "append", ())
    assert {d.key for d in not_key_cards(session.view().questions)} == {expected}


def test_an_unknown_key_is_refused_and_leaves_the_session_untouched(
    project_dir: Path, sql_file: Path
) -> None:
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    with pytest.raises(UnknownAnswerError, match="no question with key") as excinfo:
        session.answer("tier2.append.nope.sql:99", "append", ())

    message = str(excinfo.value)
    assert "tier2.append.nope.sql:99" in message
    # Diagnosable: the refusal names what this conversion does ask.
    assert f"tier2.append.{sql_file.name}:0" in message

    assert session.answers == {}
    assert len(not_key_cards(session.view().questions)) == 1


def test_a_kind_the_question_does_not_offer_is_refused(project_dir: Path, sql_file: Path) -> None:
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    (question,) = not_key_cards(session.view().questions)

    with pytest.raises(ValueError, match="offers no 'var' option") as excinfo:
        session.answer(question.key, "var", ())

    assert "append, merge, merge_checked" in str(excinfo.value)
    assert session.answers == {}


def test_a_decision_that_asks_nothing_cannot_be_answered(project_dir: Path, sql_file: Path) -> None:
    """Spec 3.3: a Tier-2 Decision is not necessarily a question. The rewrite
    Decision is tier 2 and carries a `chosen`, and a session keying on either
    of those would accept an answer to something nobody was asked.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    (rewrite,) = [d for d in session.current().decisions if d.key.startswith("assemble.rewrite.")]
    assert rewrite.tier == 2
    assert rewrite.chosen
    assert not rewrite.question

    with pytest.raises(UnknownAnswerError, match="asks no question") as excinfo:
        session.answer(rewrite.key, "append", ())

    assert rewrite.key in str(excinfo.value)
    assert session.answers == {}


def test_an_answer_the_assembler_refuses_is_not_recorded(project_dir: Path, sql_file: Path) -> None:
    """`answer_for` accepts two columns for a checked merge -- the option asks
    for columns and got some -- and the assembler is where the one-column
    limit of dbt's unique test is enforced. If the session recorded the
    answer and left the refusal to the next render, one bad answer would make
    every later call raise and the conversation would be over.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    (question,) = not_key_cards(session.view().questions)

    with pytest.raises(UnknownAnswerError, match="can name only one column"):
        session.answer(question.key, "merge_checked", ("order_id", "amount"))

    assert session.answers == {}
    still = session.current()
    (model,) = still.models
    assert model.incremental_strategy == "append"
    assert model.unique_key == ()
    assert still.tests == ()


def test_two_questions_of_different_families_are_answered_independently(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """One key comes from a tier-2 pass and embeds the source path, the other
    from assemble and does not. A session that only looked up one family
    could not answer the other at all.
    """
    sql = sql_script(VARIABLE_AND_APPEND)
    session = Session(project=project_dir, sql=sql, dialect="tsql", answers={})

    # Pipeline order, which is the order the guide asks them in.
    assert [d.key for d in not_key_cards(session.view().questions)] == [
        f"tier2.append.{sql.name}:1",
        "assemble.variable.cutoff",
    ]
    append_key, variable_key = (d.key for d in not_key_cards(session.view().questions))

    session.answer(variable_key, "inline", ())
    session.answer(append_key, "merge", ("order_id",))

    (model,) = session.current().models
    assert model.unique_key == ("order_id",)
    assert "'2024-01-01'" in model.body
    assert "var('cutoff')" not in model.body
    assert session.answers == {
        variable_key: ("inline", ()),
        append_key: ("merge", ("order_id",)),
    }


def test_an_option_that_names_its_own_key_refuses_columns(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """A MERGE's ON clause already named the key, so this question's options
    spell it and take no columns -- the mirror image of an append question,
    whose merge options are keyless and require them. Whether columns travel
    with an answer is the option's business, not the caller's.
    """
    sql = sql_script(ONE_MERGE)
    session = Session(project=project_dir, sql=sql, dialect=None, answers={})
    (question,) = not_key_cards(session.view().questions)
    assert [option.kind for option in question.options] == ["merge", "append", "merge_checked"]
    assert [option.columns_prompt for option in question.options] == ["", "", ""]

    with pytest.raises(ValueError, match="names its own key") as excinfo:
        session.answer(question.key, "merge", ("id",))
    assert "('id',)" in str(excinfo.value)
    assert session.answers == {}

    session.answer(question.key, "merge_checked", ())
    change = session.current()
    (model,) = change.models
    assert model.unique_key == ("id",)
    assert change.tests == (SchemaTest(model=model.name, column="id", test="unique"),)


def test_the_columns_an_answer_needs_are_read_off_the_pristine_question(
    project_dir: Path, sql_file: Path
) -> None:
    """The requirement a screen can see and the requirement an answer must
    meet are not the same after the first answer: the rebuilt options name
    their key and ask for nothing, while the answer still goes to the
    pristine question, which asks. `SessionView.prompts` is the only honest
    source for a picker, and this is why the view carries it.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    (question,) = not_key_cards(session.view().questions)
    # Each option asks for as many columns as it takes: the checked merge
    # takes one column, the plain merge one or more.
    key_prompt = "the column that identifies a row uniquely"
    assert session.view().prompts[question.key] == {
        "append": "",
        "merge": "one or more columns that together identify a row uniquely",
        "merge_checked": key_prompt,
    }

    session.answer(question.key, "merge_checked", ("order_id",))
    (rebuilt,) = [d for d in session.current().decisions if d.key == question.key]

    # What a screen rendering the rebuilt Decision would conclude ...
    assert [option.columns_prompt for option in rebuilt.options] == ["", "", ""]
    # ... and what the answer actually still needs.
    assert session.view().prompts[question.key]["merge_checked"] == key_prompt
    with pytest.raises(ValueError, match="got no columns"):
        session.answer(question.key, "merge_checked", ())


def test_questions_are_the_decisions_that_ask_something(project_dir: Path, sql_file: Path) -> None:
    """Spec 3.3: key on `question`, never on `tier` or on the presence of
    `chosen`. This conversion carries a Decision that would be picked up by
    either of the wrong two.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    change = session.current()

    (question,) = not_key_cards(session.view().questions)
    assert [d.key for d in not_key_cards(session.view().questions)] == [
        f"tier2.append.{sql_file.name}:0"
    ]

    # One Decision that is tier 2 AND carries a `chosen` AND asks nothing --
    # two separate any()s could be satisfied by two different Decisions and
    # would prove nothing about either wrong rule.
    assert any(d.tier == 2 and d.chosen and not d.question for d in change.decisions)
    # And `chosen` is wrong in the other direction too: the question carries
    # one as well, so it separates nothing.
    assert question.chosen == "append every row"


def test_the_session_holds_paths_rather_than_a_snapshot_of_one_run(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """Spec 4.3: the answer loop re-runs the pipeline. A session that cached
    a run would go on describing a script the file no longer contains -- and
    would hold out keys nothing can be answered against.

    The second script is a MERGE so that both the run a screen renders and
    the pristine run an answer is resolved against have to have moved: a
    cache on either one alone leaves one of these assertions wrong.
    """
    sql = sql_script(ONE_APPEND_ELSEWHERE)
    session = Session(project=project_dir, sql=sql, dialect=None, answers={})
    assert [model.name for model in session.current().models] == ["daily_totals"]
    assert [d.key for d in not_key_cards(session.view().questions)] == [
        f"tier2.append.{sql.name}:0"
    ]

    sql.write_text(ONE_MERGE, encoding="utf-8")

    assert [model.name for model in session.current().models] == ["stg_dim_c"]
    assert [d.key for d in not_key_cards(session.view().questions)] == [f"tier2.merge.{sql.name}:0"]
    assert session.view().prompts[f"tier2.merge.{sql.name}:0"] == {
        "merge": "",
        "append": "",
        "merge_checked": "",
    }


def test_a_session_given_answers_up_front_applies_them(project_dir: Path, sql_file: Path) -> None:
    """`answers` is an ordinary field, so a caller can build a session that
    already holds some -- the shape a later slice needs to reload one. They
    go through the same resolution as an answer given by `answer`.
    """
    key = f"tier2.append.{sql_file.name}:0"
    session = Session(
        project=project_dir, sql=sql_file, dialect=None, answers={key: ("merge", ("order_id",))}
    )
    (model,) = session.current().models
    assert model.incremental_strategy == "merge"
    assert model.unique_key == ("order_id",)


def test_the_answers_dict_the_caller_passed_in_is_the_one_that_is_updated(
    project_dir: Path, sql_file: Path
) -> None:
    """A caller holding the dict it handed over sees what the session
    recorded, and sees nothing after a refusal.
    """
    held: dict[str, tuple[str, tuple[str, ...]]] = {}
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers=held)
    (question,) = not_key_cards(session.view().questions)

    session.answer(question.key, "merge", ("order_id",))
    assert held == {question.key: ("merge", ("order_id",))}

    with pytest.raises(UnknownAnswerError, match="can name only one column"):
        session.answer(question.key, "merge_checked", ("order_id", "amount"))
    # The answer that already stood is still there, unaltered by the refusal.
    assert held == {question.key: ("merge", ("order_id",))}


def test_a_conversion_with_nothing_to_answer_is_not_an_error(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """Spec 7's "nothing to answer" row. A clean script is the common case
    and must come back as a conversion with no questions, not as a failure.
    """
    sql = sql_script(NO_QUESTIONS)
    session = Session(project=project_dir, sql=sql, dialect="tsql", answers={})
    change = session.current()
    assert not_key_cards(session.view().questions) == ()
    assert [d.key for d in session.view().questions] == ["assemble.key.dim_people"]
    assert [model.name for model in change.models] == ["stg_dim_people"]


def test_two_sessions_do_not_share_an_answers_dict(project_dir: Path, sql_file: Path) -> None:
    one = Session(project=project_dir, sql=sql_file, dialect=None)
    other = Session(project=project_dir, sql=sql_file, dialect=None)
    (question,) = not_key_cards(one.view().questions)
    one.answer(question.key, "append", ())
    assert one.answers == {question.key: ("append", ())}
    assert other.answers == {}


def test_the_unused_append_answer_is_still_the_conversion_as_it_stood(
    project_dir: Path, sql_file: Path
) -> None:
    """Answering "append every row" chooses what the engine already proposed.
    It must be recorded all the same -- a user who picked it made a decision,
    and a session that dropped it would show an unanswered question again.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    (question,) = not_key_cards(session.view().questions)
    before = session.current()

    session.answer(question.key, "append", ())
    after = session.current()

    assert session.answers == {question.key: ("append", ())}
    assert after.models == before.models
    (rebuilt,) = [d for d in after.decisions if d.key == question.key]
    assert rebuilt.chosen == "append every row"


def test_the_sql_and_the_project_are_read_where_the_session_was_pointed(
    project_dir: Path, sql_file: Path, fake_dbt: FakeDbt
) -> None:
    """The project is read per run too, so a session is a live view of two
    paths rather than a copy of either.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None, answers={})
    assert session.current().project_name == "jaffle_shop"

    (project_dir / "dbt_project.yml").write_text(
        "name: renamed_shop\nversion: '1.0'\nprofile: jaffle_shop\n", encoding="utf-8"
    )
    # What `dbt parse` finds now: the same model files, with no models config.
    fake_dbt.maps[project_dir] = edited_map(
        project_dir,
        "jaffle_shop",
        models={
            path.relative_to(project_dir).as_posix(): None
            for path in sorted((project_dir / "models").rglob("*.sql"))
        },
    )
    assert session.current().project_name == "renamed_shop"


def test_a_dialect_is_carried_into_every_run(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """The DECLARE only parses as T-SQL. A session that dropped the dialect
    would classify it as unsupported and never ask the variable's question.
    """
    sql = sql_script(VARIABLE_AND_APPEND)
    with_dialect = Session(project=project_dir, sql=sql, dialect="tsql", answers={})
    without = Session(project=project_dir, sql=sql, dialect=None, answers={})

    assert "assemble.variable.cutoff" in [
        d.key for d in not_key_cards(with_dialect.view().questions)
    ]
    assert "assemble.variable.cutoff" not in [
        d.key for d in not_key_cards(without.view().questions)
    ]
    assert with_dialect.current().dialect == "tsql"
    assert without.current().dialect is None


def test_a_held_answer_whose_question_the_script_no_longer_asks_is_named(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """A session is a live view of two paths, so an edit to the SQL can strand
    an answer: its tier-2 key embeds a statement's position in a file that has
    changed. Every accessor refuses while one is held -- an answer the run
    cannot apply is an answer the user gave and the screen would not show --
    and `answer` refuses with them, because it resolves the whole set before
    it can validate anything. So the refusal has to come with the list and a
    way to act on it, or a conversation ends at an error with no door out.
    """
    sql = sql_script(ONE_APPEND_ELSEWHERE)
    session = Session(project=project_dir, sql=sql, dialect=None)
    (question,) = not_key_cards(session.view().questions)
    session.answer(question.key, "merge", ("order_id",))

    sql.write_text(ONE_MERGE, encoding="utf-8")
    asked = f"tier2.merge.{sql.name}:0"

    assert session.stale_answers() == (question.key,)
    with pytest.raises(UnknownAnswerError, match="no question with key"):
        session.current()
    # A new and perfectly good answer cannot get in past the stale one ...
    with pytest.raises(UnknownAnswerError, match="no question with key"):
        session.answer(asked, "merge_checked", ())
    assert session.answers == {question.key: ("merge", ("order_id",))}

    # ... until the stale one is dropped, which is the way forward.
    assert session.drop_stale_answers() == (question.key,)
    assert session.stale_answers() == ()
    assert session.answers == {}

    session.answer(asked, "merge_checked", ())
    (model,) = session.current().models
    assert model.unique_key == ("id",)


def test_nothing_is_stale_while_the_script_still_asks_for_it(
    project_dir: Path, sql_file: Path
) -> None:
    """The other half: a view that named every answer, or a drop that cleared
    good ones, would pass the test above and end every conversation here.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None)
    (question,) = not_key_cards(session.view().questions)
    assert session.stale_answers() == ()

    session.answer(question.key, "merge", ("order_id",))
    assert session.stale_answers() == ()
    assert session.drop_stale_answers() == ()
    assert session.answers == {question.key: ("merge", ("order_id",))}
    assert session.current().models[0].unique_key == ("order_id",)


def test_what_each_accessor_costs_in_pipeline_runs(
    project_dir: Path, sql_file: Path, pipeline_runs: list[Path]
) -> None:
    """Spec 4.3 forbids a cache, so every accessor is a whole conversion --
    17 ms for 8 statements, 149 ms for 80. What is left to control is how many
    a screen takes, and this is the number Task 6 builds against.

    Resolving an answer needs the pristine run as well as the answered one;
    resolving nothing does not, and every screen before the first answer is in
    that case.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None)

    session.current()
    assert len(pipeline_runs) == 1

    pipeline_runs.clear()
    (question,) = not_key_cards(session.view().questions)
    assert len(pipeline_runs) == 1

    pipeline_runs.clear()
    session.answer(question.key, "merge", ("order_id",))
    assert len(pipeline_runs) == 2

    pipeline_runs.clear()
    session.current()
    assert len(pipeline_runs) == 2

    # One screen: the change to render, the questions to ask, and the columns
    # every one of them will need -- from the same two runs, not two per
    # question.
    pipeline_runs.clear()
    view = session.view()
    assert len(pipeline_runs) == 2
    assert len(view.prompts) == len(view.questions)


def test_view_agrees_with_the_accessors_it_gathers(project_dir: Path, sql_file: Path) -> None:
    """`view` is the same runs as `current`, not a second way of computing a
    page. If it could disagree it would be the drifting second path spec 4.3
    exists to forbid.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None)
    (question,) = not_key_cards(session.view().questions)
    session.answer(question.key, "merge_checked", ("order_id",))

    view = session.view()
    change = session.current()
    assert view.change == change
    assert view.questions == tuple(d for d in change.decisions if d.question)
    assert (
        view.prompts[question.key]["merge_checked"] == "the column that identifies a row uniquely"
    )


def test_a_view_of_a_conversion_with_nothing_to_answer_carries_no_prompts(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    sql = sql_script(NO_QUESTIONS)
    view = Session(project=project_dir, sql=sql, dialect="tsql").view()
    assert not_key_cards(view.questions) == ()
    assert set(view.prompts) == {"assemble.key.dim_people"}
    assert [model.name for model in view.change.models] == ["stg_dim_people"]


def test_the_paths_a_session_was_built_with_cannot_move(
    project_dir: Path, sql_file: Path, sql_script: Callable[[str], Path]
) -> None:
    """Spec 11.7: every tier-2 key a session hands out embeds `sql`. Moving
    the field mid-conversation invalidates all of them at once, which is the
    failure this whole design is arranged around, and a docstring saying the
    paths do not move is not what stops them.
    """
    session = Session(project=project_dir, sql=sql_file, dialect=None)
    (question,) = not_key_cards(session.view().questions)
    session.answer(question.key, "append", ())

    with pytest.raises(dataclasses.FrozenInstanceError, match="sql"):
        _reassign(session, "sql", sql_script(ONE_MERGE))
    with pytest.raises(dataclasses.FrozenInstanceError, match="project"):
        _reassign(session, "project", project_dir.parent)

    assert [d.key for d in not_key_cards(session.view().questions)] == [question.key]


TWO_KEY_APPEND = (
    "INSERT INTO order_lines SELECT order_id, line_no, SUM(amount) AS amount FROM stg_lines "
    "GROUP BY order_id, line_no;\n"
)


def test_a_held_yes_goes_stale_when_a_merge_answer_changes_the_proposal(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """I2: the held "Yes" said yes to order_id, line_no (the GROUP BY). A
    merge answer on order_id makes the card propose another key, so the held
    Yes confirms nothing: it is stale, and no test is written on the new
    column."""
    session = Session(project=project_dir, sql=sql_script(TWO_KEY_APPEND))
    (card,) = [d for d in session.view().questions if d.key.startswith("assemble.key.")]
    (merge,) = not_key_cards(session.view().questions)
    session.answer(card.key, "key_yes:order_id,line_no")
    assert [t.columns for t in session.view().change.singular_tests] == [("order_id", "line_no")]

    session.answer(merge.key, "merge", ("order_id",))

    assert session.stale_answers() == (card.key,)
    with pytest.raises(UnknownAnswerError, match="does not offer 'Yes: order_id, line_no'"):
        session.current()
    assert session.drop_stale_answers() == (card.key,)
    change = session.current()
    assert change.tests == ()
    assert change.singular_tests == ()
    assert change.models[0].unique_key == ("order_id",)


NO_ID_APPEND = "INSERT INTO region_sales SELECT region, amount FROM stg_sales;\n"


def test_a_yes_that_only_a_merge_answer_offers_can_be_answered(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """Ruling S4b-3: with no answer the key card proposes nothing, so it
    offers no Yes. The merge answer on region makes it propose region. The
    session resolves held answers to a fixpoint, so that Yes holds."""
    session = Session(project=project_dir, sql=sql_script(NO_ID_APPEND))
    (card,) = [d for d in session.view().questions if d.key.startswith("assemble.key.")]
    assert [o.kind for o in card.options] == ["key_change", "key_unknown"]
    (merge,) = not_key_cards(session.view().questions)
    session.answer(merge.key, "merge", ("region",))

    session.answer(card.key, "key_yes:region")

    change = session.current()
    assert [(t.column, t.test) for t in change.tests] == [
        ("region", "unique"),
        ("region", "not_null"),
    ]
    assert session.stale_answers() == ()
    # Without the merge answer, the Yes has no question to answer: it is stale.
    del session.answers[merge.key]
    assert session.stale_answers() == (card.key,)


# ---------------------------------------------------------------- one read


def test_each_model_names_the_statements_it_was_built_from_in_its_own_read(
    project_dir: Path, sql_script: Callable[[str], Path]
) -> None:
    """`AssembledModel.source_indices` index `SessionView.statements`, which
    come from the same read as the change. The dialect decides where the
    statements split, so the pairing is checked with a dialect too. A GRANT
    is folded into the model it names (`folded_indices`)."""
    tsql = (
        "DECLARE @cutoff DATE = '2024-01-01';\n"
        "INSERT INTO revenue_events SELECT order_id, amount FROM raw_orders "
        "WHERE order_date >= @cutoff;\n"
        "GRANT SELECT ON revenue_events TO analyst;\n"
    )
    session = Session(project=project_dir, sql=sql_script(tsql), dialect="tsql")
    view = session.view()

    (model,) = view.change.models
    assert [view.statements[i].raw.text for i in model.source_indices] == [
        "INSERT INTO revenue_events SELECT order_id, amount FROM raw_orders "
        "WHERE order_date >= @cutoff"
    ]
    assert model.grants
    assert [view.statements[i].raw.text for i in model.folded_indices] == [
        "GRANT SELECT ON revenue_events TO analyst"
    ]
    assert session.view().statements == view.statements


def test_a_project_that_breaks_after_the_session_started_is_refused_with_the_setup_text(
    project_dir: Path, sql_file: Path, fake_dbt: FakeDbt
) -> None:
    """The default `read_context` parses the project on each conversion, so a
    project edited into a broken state refuses the next conversion with the
    setup text and dbt's first error line."""
    from dbtw.core.context.load import ContextLoadError
    from dbtw.core.dbtrun import Completed

    session = Session(project=project_dir, sql=sql_file)
    assert session.current().models

    fake_dbt.parse = Completed(2, "", "Compilation Error in model stg_orders")

    with pytest.raises(ContextLoadError, match="Compilation Error in model stg_orders"):
        session.current()


# ---------------------------------------------------------------- stale folder answers

_CHAIN = (
    "INSERT INTO revenue_events SELECT order_id, amount FROM raw_orders;\n"
    "INSERT INTO revenue_daily SELECT order_id, amount FROM revenue_events;\n"
)


def test_a_held_folder_answer_whose_folder_is_gone_is_stale_and_asked_again(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], fake_dbt: FakeDbt
) -> None:
    """The person puts revenue_daily in models/intermediate/. The team then
    renames that folder to models/core/, and the next parse has no
    models/intermediate/. The question is still asked, but it no longer
    offers the held answer: that answer is stale, not a server error."""
    import shutil

    from tests.contexts import PROJECTS

    project = tmp_path_factory.mktemp("proj") / "three_layers"
    shutil.copytree(PROJECTS / "three_layers", project)
    session = Session(project=project, sql=sql_script(_CHAIN))
    key = "assemble.layer.revenue_daily"
    session.answer(key, "folder:models/intermediate")

    fake_dbt.maps[project] = edited_map(
        project,
        "three_layers",
        models={
            "models/staging/stg_orders.sql": None,
            "models/core/int_orders_joined.sql": None,
            "models/marts/fct_orders.sql": None,
        },
        sources=[("models/staging/sources.yml", "raw", "orders")],
        reads={
            "stg_orders": ["raw.orders"],
            "int_orders_joined": ["stg_orders"],
            "fct_orders": ["int_orders_joined"],
        },
    )

    assert session.stale_answers() == (key,)
    with pytest.raises(UnknownAnswerError, match="offers no 'folder:models/intermediate'"):
        session.current()
    assert session.drop_stale_answers() == (key,)
    assert session.answers == {}
    (question,) = [d for d in session.view().questions if d.key == key]
    assert [o.folder for o in question.options] == ["models/core", "models/marts"]


# ---------------------------------------------------------------- the name of a paste


@pytest.mark.parametrize(
    ("typed", "staged"),
    [
        ("weekly_revenue", "weekly_revenue.sql"),
        (" weekly_revenue.sql ", "weekly_revenue.sql"),
        ("weekly_revenue.SQL", "weekly_revenue.sql"),
        ("_draft2", "_draft2.sql"),
    ],
)
def test_a_paste_is_staged_under_the_name_the_person_gave(typed: str, staged: str) -> None:
    from dbtw.web.state import pasted_file_name

    assert pasted_file_name(typed) == staged


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("   ", "Name the pasted SQL"),
        (".sql", "Name the pasted SQL"),
        ("../up", "is not one plain file name"),
        ("a\\b", "is not one plain file name"),
        ("a\x00b", "is not one plain file name"),
        (".hidden", "starts with a dot"),
        ("a b", "cannot be the name of a dbt model"),
        ("9lives", "cannot be the name of a dbt model"),
    ],
)
def test_a_paste_name_that_cannot_name_a_model_is_refused_and_says_why(
    typed: str, said: str
) -> None:
    from dbtw.web.state import UnnamedPasteError, pasted_file_name

    with pytest.raises(UnnamedPasteError, match=said):
        pasted_file_name(typed)
