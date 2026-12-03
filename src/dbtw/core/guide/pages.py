"""The pages of the guide, and the rule that each page teaches one thing.

A page is a unit of explanation: it teaches at most one glossary term, and it
may use only terms that an earlier page of the same job taught (or that the
reader already knows). `check_job` holds the rule, so a new page cannot break
it without a test failing.

`title` and `action` are keys in `dbtw.core.copy`. `teaches` and `uses` are
`Term.name` values from `dbtw.core.teach.GUIDE_TERMS`. `template` is a path under
`templates/guide/`.

A job card shows `job.<key>.title`, `job.<key>.line` and `job.<key>.quote`.
The card `later` has no quote, because it is not a job yet. A template must
show the quote only when the key exists.
"""

from __future__ import annotations

from dataclasses import dataclass

from dbtw.core import copy
from dbtw.core.teach import GUIDE_TERMS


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
    """A job. `build_select` is the dbt selection that its build page builds.

    A writing job of S4 sets it from the files that it wrote. A job with build
    pages and no selection shows that it has nothing to build.
    """

    key: str
    writes: bool
    available: bool
    pages: tuple[Page, ...]
    build_select: tuple[str, ...] = ()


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


def _turn_page(key: str, teaches: str | None, *uses: str) -> Page:
    return Page(
        key=key,
        title=f"page.turn.{key}.title",
        template=f"turn/{key}.html",
        teaches=teaches,
        uses=uses,
    )


# "Start your branch" (spec 16.2). S2 has no action on it; the writing jobs of
# S4 put it before their first write.
BRANCH_PAGE = _turn_page("branch", "branch")

# The end of every writing job (spec 7.10.5 and 16.3.2): four pages and the
# dashboards page. No page has an action: the person runs the commands.
YOUR_TURN_PAGES: tuple[Page, ...] = (
    _turn_page("look", None),
    _turn_page("commit", "commit", "branch"),
    _turn_page("push", "push", "commit", "branch"),
    _turn_page("review", "pull request", "push", "branch"),
    _turn_page("dashboards", None, "pull request"),
)


def with_your_turn(pages: tuple[Page, ...]) -> tuple[Page, ...]:
    """`pages`, then the your-turn pages. A writing job ends this way."""
    return (*pages, *YOUR_TURN_PAGES)


# "Build in your area" (spec 7.10.3, cut into two pages by section 16.2 page 8).
# The templates are in run/, not build/: .gitignore excludes every build/ folder.
BUILD_PAGES: tuple[Page, ...] = (
    Page(
        key="area",
        title="page.area.title",
        template="run/area.html",
        teaches="development area",
    ),
    Page(
        key="build",
        title="page.build.title",
        template="run/build.html",
        teaches="dbt build",
        uses=("development area",),
        action="page.build.action",
    ),
)


def with_build(pages: tuple[Page, ...]) -> tuple[Page, ...]:
    """`pages`, then the build pages."""
    return (*pages, *BUILD_PAGES)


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
    glossary = {term.name for term in GUIDE_TERMS}
    taught = set(known)
    # Taught by a page of this job. A known term may show again as a reminder.
    taught_here: set[str] = set()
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
            if page.teaches in taught_here:
                messages.append(
                    copy.text("guide.check.taught_twice", page=page.key, term=page.teaches)
                )
            if page.teaches in glossary:
                taught.add(page.teaches)
                taught_here.add(page.teaches)
            else:
                messages.append(
                    copy.text("guide.check.unknown_term", page=page.key, term=page.teaches)
                )
    return tuple(messages)
