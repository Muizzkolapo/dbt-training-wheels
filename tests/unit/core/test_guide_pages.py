from __future__ import annotations

from dbtw.core import copy
from dbtw.core.guide import JOBS, Job, Page, check_job
from dbtw.core.teach import GLOSSARY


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


def test_nine_cards_in_order_and_only_the_tour_is_open() -> None:
    assert [j.key for j in JOBS] == [
        "tour", "add", "change", "exists", "trace", "fix", "seed", "tests", "later",
    ]  # fmt: skip
    assert [j.key for j in JOBS if j.available] == ["tour"]
    assert all(j.pages == () for j in JOBS[1:])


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
