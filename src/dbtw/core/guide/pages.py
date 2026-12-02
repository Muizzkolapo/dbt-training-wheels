"""The pages of the guide, and the rule that each page teaches one thing.

A page is a unit of explanation: it teaches at most one glossary term, and it
may use only terms that an earlier page of the same job taught (or that the
reader already knows). `check_job` holds the rule, so a new page cannot break
it without a test failing.

`title` and `action` are keys in `dbtw.core.copy`. `teaches` and `uses` are
`Term.name` values from `dbtw.core.teach`. `template` is a path under
`templates/guide/`.

A job card shows `job.<key>.title`, `job.<key>.line` and `job.<key>.quote`.
The card `later` has no quote, because it is not a job yet. A template must
show the quote only when the key exists.
"""

from __future__ import annotations

from dataclasses import dataclass

from dbtw.core import copy
from dbtw.core.teach import GLOSSARY


@dataclass(frozen=True, slots=True)
class Page:
    """One page. `uses` is the earlier terms the page body names; not the page's own term."""

    key: str
    title: str
    template: str
    teaches: str | None = None
    uses: tuple[str, ...] = ()
    action: str | None = None


@dataclass(frozen=True, slots=True)
class Job:
    key: str
    writes: bool
    available: bool
    pages: tuple[Page, ...]


def _tour_page(key: str, teaches: str | None, *uses: str) -> Page:
    return Page(
        key=key,
        title=f"page.tour.{key}.title",
        template=f"tour/{key}.html",
        teaches=teaches,
        uses=uses,
    )


TOUR_PAGES: tuple[Page, ...] = (
    _tour_page("folders", "model"),
    _tour_page("staging", "staging", "model"),
    _tour_page("mart", "mart", "model"),
    _tour_page("materialized", "materialized", "model", "staging", "mart"),
    _tour_page("data_moves", "source()", "model", "staging", "mart"),
    _tour_page("ref", "ref()", "model"),
    # The rendered rule decides the term at render time. Each rule text names models.
    _tour_page("rule", None, "model"),
)

JOBS: tuple[Job, ...] = (
    Job(key="tour", writes=False, available=True, pages=TOUR_PAGES),
    Job(key="add", writes=True, available=False, pages=()),
    Job(key="change", writes=True, available=False, pages=()),
    Job(key="exists", writes=False, available=False, pages=()),
    Job(key="trace", writes=False, available=False, pages=()),
    Job(key="fix", writes=False, available=False, pages=()),
    Job(key="seed", writes=True, available=False, pages=()),
    Job(key="tests", writes=True, available=False, pages=()),
    Job(key="later", writes=False, available=False, pages=()),
)


def check_job(job: Job, known: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """One message for each way that `job` breaks the one-page-one-thing rule."""
    glossary = {term.name for term in GLOSSARY}
    taught = set(known)
    seen_keys: set[str] = set()
    messages: list[str] = [
        copy.text("guide.check.unknown_known_term", term=term) for term in sorted(known - glossary)
    ]
    for page in job.pages:
        if page.key in seen_keys:
            messages.append(copy.text("guide.check.duplicate_key", page=page.key))
        seen_keys.add(page.key)
        for term in page.uses:
            if term not in glossary:
                messages.append(copy.text("guide.check.unknown_term", page=page.key, term=term))
            elif term == page.teaches:
                messages.append(copy.text("guide.check.redundant_use", page=page.key, term=term))
            elif term not in taught:
                messages.append(
                    copy.text("guide.check.used_before_taught", page=page.key, term=term)
                )
        if page.teaches is not None:
            if page.teaches in glossary:
                taught.add(page.teaches)
            else:
                messages.append(
                    copy.text("guide.check.unknown_term", page=page.key, term=page.teaches)
                )
    return tuple(messages)
