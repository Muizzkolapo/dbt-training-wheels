"""The pages of the add job (spec 16.2), and the one-page-one-thing rule over
the pages that one person sees (spec 16.1.5)."""

from __future__ import annotations

import pytest
from tests.unit.passes.test_plain_register import JARGON
from tests.unit.test_ste_wording import findings

from dbtw.core import copy
from dbtw.core.guide import (
    ADD_PAGES,
    BRANCH_PAGE,
    BUILD_PAGES,
    JOBS,
    TOUR_PAGES,
    YOUR_TURN_PAGES,
    FileKind,
    Job,
    Page,
    card_page,
    check_instances,
    check_job,
    file_page,
)
from dbtw.core.teach import ADD_TERMS, GUIDE_TERMS

NEW_TERMS = ("grain", "reuse", "seed", "primary key", "data test", "source declaration")


def _page(key: str) -> Page:
    (page,) = [p for p in ADD_PAGES if p.key == key]
    return page


def _add_job() -> Job:
    return Job(key="add", writes=True, available=True, pages=ADD_PAGES)


# ---------------------------------------------------------------- declarations


def test_add_pages_are_declared_in_order() -> None:
    own = ADD_PAGES[: len(ADD_PAGES) - len(BUILD_PAGES) - len(YOUR_TURN_PAGES)]
    declared = [(p.key, p.template, p.repeat, p.optional, p.teaches, p.uses, p.action) for p in own]
    card = ("add/card.html", "card", True)
    file = ("add/file.html", "file", True)
    assert declared == [
        ("paste", "add/paste.html", None, False, None, (), "page.paste.action"),
        ("area_pick", "add/area.html", None, False, "model", (), "page.area_pick.action"),
        ("close", "add/close.html", None, True, "grain", ("model",), "page.close.action"),
        ("branch", "turn/branch.html", None, False, "branch", (), "page.branch.action"),
        ("sql", "add/sql.html", "model", False, None, ("model",), None),
        ("card_reuse", *card, "reuse", ("model",), "page.card.action"),
        ("card_clean_copy", *card, "staging", ("model",), "page.card.action"),
        ("card_seed", *card, "seed", ("model",), "page.card.action"),
        ("card_key", *card, "primary key", ("model",), "page.card.action"),
        ("card_incremental", *card, "incremental", ("model",), "page.card.action"),
        ("card_other", *card, None, ("model",), "page.card.action"),
        ("file_model", *file, None, ("model",), "page.file.action"),
        ("file_schema", *file, "data test", ("model",), "page.file.action"),
        ("file_sources", *file, "source declaration", ("model",), "page.file.action"),
        ("file_seed", *file, None, ("seed",), "page.file.action"),
        ("file_key_test", *file, "data test", ("primary key",), "page.file.action"),
    ]
    assert ADD_PAGES[len(own) :] == (*BUILD_PAGES, *YOUR_TURN_PAGES)
    assert _page("branch") == BRANCH_PAGE


def test_add_job_declarations_pass_check_job() -> None:
    """An optional page's term counts as taught for the later declarations."""
    assert check_job(_add_job()) == ()


def test_add_job_declarations_pass_check_job_after_the_tour() -> None:
    """A person who took the tour sees reminders, not a second teach."""
    tour = frozenset(p.teaches for p in TOUR_PAGES if p.teaches is not None)
    assert "model" in tour and "staging" in tour
    assert check_job(_add_job(), known=tour) == ()


def test_add_job_is_declared_and_open() -> None:
    """The declaration lists each page once. The guide serves the pages of the work."""
    (add,) = [j for j in JOBS if j.key == "add"]
    assert add.pages == ADD_PAGES
    assert add.writes is True
    assert add.available is True


def test_the_branch_page_has_its_action() -> None:
    assert BRANCH_PAGE.action == "page.branch.action"
    assert copy.text("page.branch.action") == "Start the branch"


def test_the_tour_rule_page_repeats_and_no_other_tour_page_does() -> None:
    assert {p.key: p.repeat for p in TOUR_PAGES if p.repeat is not None} == {"rule": "rule"}


def test_no_build_or_your_turn_page_repeats_or_is_optional() -> None:
    for page in (BRANCH_PAGE, *BUILD_PAGES, *YOUR_TURN_PAGES):
        assert (page.repeat, page.optional) == (None, False), page.key


def test_every_add_title_and_action_is_copy() -> None:
    for page in ADD_PAGES:
        assert page.title in copy.COPY, page.key
        assert page.action is None or page.action in copy.COPY, page.key
    own = [p for p in ADD_PAGES if p not in (*BUILD_PAGES, *YOUR_TURN_PAGES, BRANCH_PAGE)]
    assert all(p.title == f"page.{p.key}.title" for p in own)
    assert "page.card.locked" in copy.COPY


def test_each_add_title_is_one_short_sentence_of_its_own() -> None:
    """Spec 16.1.1: the title states the purpose in one short sentence. A card
    or file title is shared by each instance, so it holds no placeholder."""
    titles = [copy.COPY[p.title] for p in ADD_PAGES]
    assert len(set(titles)) == len(titles)
    for page in ADD_PAGES:
        title = copy.COPY[page.title]
        assert "{" not in title, page.key
        assert len(title.split()) <= 10, page.key
        assert findings(title) == [], page.key


# ---------------------------------------------------------------- lookups


@pytest.mark.parametrize(
    ("decision_key", "page_key"),
    [
        ("assemble.reuse.m.raw.t", "card_reuse"),
        ("assemble.clean_copy.raw.orders", "card_clean_copy"),
        ("assemble.seed.m.status", "card_seed"),
        ("assemble.key.fct_orders", "card_key"),
        ("tier2.append.x.sql:3", "card_incremental"),
        ("tier2.merge.x.sql:3", "card_incremental"),
        ("assemble.layer.m", "card_other"),
        ("assemble.variable.cutoff", "card_other"),
        ("assemble.cross_ref.other.t", "card_other"),
    ],
)
def test_every_card_kind_maps_to_one_page(decision_key: str, page_key: str) -> None:
    assert card_page(decision_key).key == page_key


def test_a_card_kind_is_read_from_the_second_segment_only() -> None:
    """A subject that contains a kind word does not change the page."""
    assert card_page("assemble.layer.reuse").key == "card_other"
    assert card_page("assemble.reuse.layer").key == "card_reuse"


@pytest.mark.parametrize(
    ("kind", "page_key"),
    [
        ("model", "file_model"),
        ("schema", "file_schema"),
        ("sources", "file_sources"),
        ("seed", "file_seed"),
        ("key_test", "file_key_test"),
    ],
)
def test_every_file_kind_maps_to_one_page(kind: FileKind, page_key: str) -> None:
    assert file_page(kind).key == page_key


def test_card_and_file_lookups_give_the_declared_pages() -> None:
    assert card_page("assemble.seed.m.s") is _page("card_seed")
    assert file_page("seed") is _page("file_seed")


# ---------------------------------------------------------------- check_instances


def _instances(*keys: str) -> tuple[Page, ...]:
    return tuple(_page(k) for k in keys)


START = ("paste", "area_pick", "branch")


def test_check_instances_passes_a_full_walk() -> None:
    """Two models, two reuse cards, a key card, and the files of both models."""
    walk = _instances(
        *START,
        "sql",
        "sql",
        "card_reuse",
        "card_reuse",
        "card_key",
        "card_other",
        "file_model",
        "file_schema",
        "file_model",
        "file_schema",
        "file_key_test",
    )
    assert check_instances((*walk, *BUILD_PAGES, *YOUR_TURN_PAGES)) == ()


def test_check_instances_allows_a_reminder_on_a_second_instance() -> None:
    walk = _instances(*START, "sql", "card_reuse", "card_reuse", "card_reuse")
    assert check_instances(walk) == ()


def test_check_instances_counts_a_term_taught_on_an_earlier_instance() -> None:
    walk = _instances(*START, "sql", "card_seed", "file_model", "file_seed")
    assert check_instances(walk) == ()


def test_check_instances_fails_a_term_used_before_any_instance_taught_it() -> None:
    walk = _instances(*START, "sql", "file_model", "file_seed")
    assert check_instances(walk) == (
        copy.text("guide.check.used_before_taught", page="file_seed", term="seed"),
    )


def test_check_instances_fails_each_term_that_no_instance_taught() -> None:
    """No key card: the key test file names a term that no instance taught.
    It teaches "data test" itself, so only the key is untaught."""
    walk = _instances(*START, "sql", "file_model", "file_key_test")
    late = "guide.check.used_before_taught"
    assert check_instances(walk) == (copy.text(late, page="file_key_test", term="primary key"),)


def test_check_instances_takes_a_known_term_as_taught() -> None:
    walk = _instances(*START, "sql", "file_model", "file_seed")
    assert check_instances(walk, known=frozenset({"seed"})) == ()


def test_check_instances_refuses_an_unknown_known_term() -> None:
    assert check_instances(_instances(*START), known=frozenset({"sead"})) == (
        copy.text("guide.check.unknown_known_term", term="sead"),
    )


def test_check_instances_refuses_a_second_page_that_teaches_the_same_term() -> None:
    """Only an instance of the same page is a reminder. Another page that
    teaches the term again is a second teach."""
    other = Page(key="other_seed", title="t", template="o.html", teaches="seed", repeat="card")
    walk = (*_instances(*START, "sql", "card_seed"), other)
    assert check_instances(walk) == (
        copy.text("guide.check.taught_twice", page="other_seed", term="seed"),
    )


def test_check_instances_refuses_a_page_that_does_not_repeat_shown_twice() -> None:
    walk = _instances(*START, "paste")
    assert check_instances(walk) == (copy.text("guide.check.duplicate_key", page="paste"),)


def test_check_instances_refuses_a_teaching_page_that_does_not_repeat_shown_twice() -> None:
    """Only a repeated page may teach its term again as a reminder."""
    walk = _instances(*START, "branch")
    assert check_instances(walk) == (
        copy.text("guide.check.duplicate_key", page="branch"),
        copy.text("guide.check.taught_twice", page="branch", term="branch"),
    )


def test_check_instances_allows_a_repeated_page_with_no_term() -> None:
    walk = _instances(*START, "sql", "file_model", "file_model", "file_model")
    assert check_instances(walk) == ()


def test_check_instances_of_no_page_finds_nothing() -> None:
    assert check_instances(()) == ()


def test_check_job_still_refuses_a_repeated_key() -> None:
    """A declaration lists each page once, a repeated page too."""
    sql = _page("sql")
    job = Job(key="x", writes=False, available=True, pages=(*_instances("area_pick"), sql, sql))
    assert check_job(job) == (copy.text("guide.check.duplicate_key", page="sql"),)


# ---------------------------------------------------------------- the new terms


def test_the_new_terms_are_guide_terms() -> None:
    assert [t.name for t in ADD_TERMS] == list(NEW_TERMS)
    names = {t.name for t in GUIDE_TERMS}
    assert set(NEW_TERMS) <= names


@pytest.mark.parametrize("name", NEW_TERMS)
def test_new_terms_are_ste(name: str) -> None:
    (term,) = [t for t in ADD_TERMS if t.name == name]
    assert findings(term.plain) == []
    sentences = [s for s in term.plain.split(". ") if s]
    assert 1 <= len(sentences) <= 2, term.plain
    lowered = term.plain.lower()
    assert [w for w in JARGON if w in lowered] == []


def test_each_add_page_term_is_a_guide_term() -> None:
    names = {t.name for t in GUIDE_TERMS}
    for page in ADD_PAGES:
        assert page.teaches is None or page.teaches in names, page.key
        assert set(page.uses) <= names, page.key


def test_two_optional_pages_may_teach_the_same_term() -> None:
    """Either optional page can be absent, so each one must be able to teach.
    When both show, the second shows the reminder."""
    walk = _instances(*START, "sql", "card_key", "file_key_test")
    assert check_instances(walk) == ()
    alone = _instances(*START, "sql", "card_key", "file_schema", "file_key_test")
    assert check_instances(alone) == ()
