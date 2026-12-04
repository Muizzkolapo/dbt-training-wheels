from __future__ import annotations

from dbtw.core import copy
from dbtw.core.guide import (
    ADD_PAGES,
    BRANCH_PAGE,
    BUILD_PAGES,
    JOBS,
    YOUR_TURN_PAGES,
    Job,
    Page,
    check_job,
    with_build,
    with_your_turn,
)
from dbtw.core.teach import GLOSSARY, GUIDE_TERMS


def _job(*pages: Page) -> Job:
    return Job(key="x", writes=False, available=True, pages=pages)


def test_every_job_follows_the_rule() -> None:
    for job in JOBS:
        assert check_job(job) == (), job.key


def test_check_job_finds_a_term_used_before_it_is_taught() -> None:
    job = _job(
        Page(key="a", title="page.tour.folders.title", template="a.html", uses=("ref()",)),
        Page(key="b", title="page.tour.ref.title", template="b.html", teaches="ref()"),
    )
    messages = check_job(job)
    assert len(messages) == 1
    assert "ref()" in messages[0]
    assert "Page a" in messages[0]


def test_known_terms_need_no_page() -> None:
    job = _job(
        Page(key="a", title="page.tour.folders.title", template="a.html", uses=("ref()",)),
        Page(key="b", title="page.tour.ref.title", template="b.html", teaches="ref()"),
    )
    assert check_job(job, known=frozenset({"ref()"})) == ()


def test_unknown_term_is_refused() -> None:
    job = _job(Page(key="a", title="t", template="a.html", teaches="stagng"))
    messages = check_job(job)
    assert len(messages) == 1
    assert "stagng" in messages[0]


def test_a_page_key_used_twice_is_refused() -> None:
    page = Page(key="dup_page", title="t", template="a.html")
    assert check_job(_job(page, page)) == (copy.text("guide.check.duplicate_key", page="dup_page"),)


def test_listing_the_own_taught_term_as_used_is_refused_as_redundant() -> None:
    job = _job(Page(key="a", title="t", template="a.html", teaches="ref()", uses=("ref()",)))
    assert check_job(job) == (copy.text("guide.check.redundant_use", page="a", term="ref()"),)


def test_an_unknown_used_term_is_refused_as_unknown_not_as_late() -> None:
    job = _job(Page(key="a", title="t", template="a.html", uses=("stagng",)))
    assert check_job(job) == (copy.text("guide.check.unknown_term", page="a", term="stagng"),)


def test_an_unknown_known_term_is_refused() -> None:
    job = _job(Page(key="a", title="t", template="a.html"))
    assert check_job(job, known=frozenset({"stagng"})) == (
        copy.text("guide.check.unknown_known_term", term="stagng"),
    )


def test_tour_declarations_name_the_terms_each_page_needs() -> None:
    uses = {p.key: p.uses for p in JOBS[0].pages}
    assert uses["materialized"] == ("model", "staging", "mart")
    assert uses["data_moves"] == ("model", "staging", "mart")
    assert uses["ref"] == ("model",)


def test_tour_order() -> None:
    assert [p.key for p in JOBS[0].pages] == [
        "folders",
        "staging",
        "mart",
        "materialized",
        "data_moves",
        "ref",
        "rule",
    ]


def test_nine_cards_in_order_and_only_the_tour_and_add_are_open() -> None:
    assert [j.key for j in JOBS] == [
        "tour", "add", "change", "exists", "trace", "fix", "seed", "tests", "later",
    ]  # fmt: skip
    assert [j.key for j in JOBS if j.available] == ["tour", "add"]
    assert JOBS[1].pages == ADD_PAGES
    assert all(j.pages == () for j in JOBS[2:])


def test_writing_jobs() -> None:
    assert {j.key for j in JOBS if j.writes} == {"add", "change", "seed", "tests"}


def test_every_card_and_page_text_exists_in_copy() -> None:
    for job in JOBS:
        for part in ("title", "line"):
            assert f"job.{job.key}.{part}" in copy.COPY
        assert (f"job.{job.key}.quote" in copy.COPY) == (job.key != "later")
        for page in job.pages:
            assert page.title in copy.COPY
            assert page.action is None or page.action in copy.COPY


def test_tour_terms_are_in_the_glossary() -> None:
    names = {t.name for t in GLOSSARY}
    for page in JOBS[0].pages:
        assert page.teaches is None or page.teaches in names
        assert set(page.uses) <= names


# ---------------------------------------------------------------- your turn


def test_your_turn_pages_are_declared_in_order() -> None:
    declared = [(p.key, p.template, p.teaches, p.uses, p.action) for p in YOUR_TURN_PAGES]
    assert declared == [
        ("look", "turn/look.html", None, (), None),
        ("commit", "turn/commit.html", "commit", ("branch",), None),
        ("push", "turn/push.html", "push", ("commit", "branch"), None),
        # Persona round 6, X2: the person says that the pull request is open.
        (
            "review",
            "turn/review.html",
            "pull request",
            ("push", "branch"),
            "page.turn.review.action",
        ),
        # Persona round 4, U7: the steps after a change request commit and push again.
        (
            "dashboards",
            "turn/dashboards.html",
            None,
            ("pull request", "branch", "commit", "push"),
            None,
        ),
    ]


def test_the_branch_page_teaches_branch() -> None:
    assert (BRANCH_PAGE.key, BRANCH_PAGE.template, BRANCH_PAGE.teaches) == (
        "branch",
        "turn/branch.html",
        "branch",
    )
    assert BRANCH_PAGE.uses == ()


def test_with_your_turn_appends_the_your_turn_pages() -> None:
    first = Page(key="a", title="page.tour.folders.title", template="a.html")
    assert with_your_turn((first,)) == (first, *YOUR_TURN_PAGES)


def test_your_turn_pages_follow_the_rule() -> None:
    with_branch = Job("w", writes=True, available=True, pages=with_your_turn((BRANCH_PAGE,)))
    assert check_job(with_branch) == ()
    without = Job("w", writes=True, available=True, pages=with_your_turn(()))
    late = "guide.check.used_before_taught"
    assert check_job(without) == (
        copy.text(late, page="commit", term="branch"),
        copy.text(late, page="push", term="branch"),
        copy.text(late, page="review", term="branch"),
        copy.text(late, page="dashboards", term="branch"),
    )


def test_your_turn_pages_follow_the_rule_when_branch_is_known() -> None:
    """A person who learned "branch" in an earlier job needs no branch page."""
    job = Job("w", writes=True, available=True, pages=with_your_turn(()))
    assert check_job(job, known=frozenset({"branch"})) == ()


def test_a_term_taught_twice_in_one_job_is_refused() -> None:
    job = _job(
        Page(key="a", title="t", template="a.html", teaches="ref()"),
        Page(key="b", title="t", template="b.html", teaches="ref()"),
    )
    assert check_job(job) == (copy.text("guide.check.taught_twice", page="b", term="ref()"),)


def test_a_writing_job_that_teaches_commit_early_is_refused() -> None:
    early = Page(key="early", title="t", template="e.html", teaches="commit")
    job = Job("w", writes=True, available=True, pages=with_your_turn((BRANCH_PAGE, early)))
    assert check_job(job) == (copy.text("guide.check.taught_twice", page="commit", term="commit"),)


def test_teaching_a_known_term_is_not_teaching_it_twice() -> None:
    """A known term shows as a reminder (spec 16.1.6). That is not a second teach."""
    job = _job(Page(key="a", title="t", template="a.html", teaches="ref()"))
    assert check_job(job, known=frozenset({"ref()"})) == ()


def test_your_turn_titles_exist_in_copy_and_terms_in_the_guide_glossary() -> None:
    names = {t.name for t in GUIDE_TERMS}
    for page in (BRANCH_PAGE, *YOUR_TURN_PAGES):
        assert page.title == f"page.turn.{page.key}.title"
        assert page.title in copy.COPY
        assert page.teaches is None or page.teaches in names
        assert set(page.uses) <= names


# ---------------------------------------------------------------- build


def test_build_pages_are_declared_in_order() -> None:
    declared = [(p.key, p.template, p.teaches, p.uses, p.action) for p in BUILD_PAGES]
    assert declared == [
        ("area", "run/area.html", "development area", (), None),
        ("build", "run/build.html", "dbt build", ("development area",), "page.build.action"),
    ]
    assert copy.text("page.build.action") == "Build now"
    assert [copy.text(p.title) for p in BUILD_PAGES] == ["Your development area", "Build now"]


def test_with_build_appends_the_build_pages() -> None:
    first = Page(key="a", title="page.tour.folders.title", template="a.html")
    assert with_build((first,)) == (first, *BUILD_PAGES)


def test_build_pages_follow_the_rule() -> None:
    job = Job("b", writes=True, available=True, pages=with_build(()), build_select=("fct_orders+",))
    assert check_job(job) == ()
    without_area = Job("b", writes=True, available=True, pages=BUILD_PAGES[1:])
    assert check_job(without_area) == (
        copy.text("guide.check.used_before_taught", page="build", term="development area"),
    )


def test_a_job_selects_nothing_to_build_unless_it_says_so() -> None:
    assert all(job.build_select == () for job in JOBS)


def test_development_area_is_a_guide_term_and_not_a_walk_term() -> None:
    assert "development area" in {t.name for t in GUIDE_TERMS}
    assert "development area" not in {t.name for t in GLOSSARY}
