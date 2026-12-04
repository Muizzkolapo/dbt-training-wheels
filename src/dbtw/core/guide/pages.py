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

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from dbtw.core import copy
from dbtw.core.teach import GUIDE_TERMS


@dataclass(frozen=True, slots=True)
class Page:
    """One page. `uses` is the earlier terms the page body names; not the page's own term.

    `repeat` names what a repeated page shows once for each item: a tour rule,
    a model of the script, a card, or a file. One person sees one instance of
    the page for each item. `optional` marks a page that a person sees only
    when the work needs it (for example a seed card).
    """

    key: str
    title: str
    template: str
    teaches: str | None = None
    uses: tuple[str, ...] = ()
    action: str | None = None
    repeat: Literal["rule", "model", "card", "file"] | None = None
    optional: bool = False


@dataclass(frozen=True, slots=True)
class Job:
    """A job. `build_select` is the dbt selection that its build page builds.

    A writing job of S4 sets it from the files that it wrote. A job with build
    pages and no selection shows that it has nothing to build. `sample` names
    the models whose first rows the build page shows after a build that passed
    (the end models of the add job).
    """

    key: str
    writes: bool
    available: bool
    pages: tuple[Page, ...]
    build_select: tuple[str, ...] = ()
    sample: tuple[str, ...] = ()


def _tour_page(
    key: str,
    teaches: str | None,
    *uses: str,
    repeat: Literal["rule"] | None = None,
) -> Page:
    return Page(
        key=key,
        title=f"page.tour.{key}.title",
        template=f"tour/{key}.html",
        teaches=teaches,
        uses=uses,
        repeat=repeat,
    )


TOUR_PAGES: tuple[Page, ...] = (
    _tour_page("folders", "model"),
    _tour_page("staging", "staging", "model"),
    _tour_page("mart", "mart", "model"),
    _tour_page("materialized", "materialized", "model", "staging", "mart"),
    _tour_page("data_moves", "source()", "model", "staging", "mart"),
    _tour_page("ref", "ref()", "model"),
    # The rendered rule decides the term at render time. Each rule text names models.
    _tour_page("rule", None, "model", repeat="rule"),
)


def _turn_page(key: str, teaches: str | None, *uses: str, action: str | None = None) -> Page:
    return Page(
        key=key,
        title=f"page.turn.{key}.title",
        template=f"turn/{key}.html",
        teaches=teaches,
        uses=uses,
        action=action,
    )


# "Start your branch" (spec 16.2). The writing jobs put it before their first write.
BRANCH_PAGE = Page(
    key="branch",
    title="page.turn.branch.title",
    template="turn/branch.html",
    teaches="branch",
    action="page.branch.action",
)

# The end of every writing job (spec 7.10.5 and 16.3.2): four pages and the
# dashboards page. The person runs the commands. The one action is on the
# review page: the person says that the pull request is open, because the tool
# cannot see a pull request (persona round 6, X2).
YOUR_TURN_PAGES: tuple[Page, ...] = (
    _turn_page("look", None),
    _turn_page("commit", "commit", "branch"),
    _turn_page("push", "push", "commit", "branch"),
    _turn_page("review", "pull request", "push", "branch", action="page.turn.review.action"),
    _turn_page("dashboards", None, "pull request", "branch", "commit", "push"),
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


FileKind = Literal["model", "schema", "sources", "seed", "key_test"]


def _card(key: str, teaches: str | None) -> Page:
    return Page(
        key=f"card_{key}",
        title=f"page.card_{key}.title",
        template="add/card.html",
        teaches=teaches,
        uses=("model",),
        action="page.card.action",
        repeat="card",
        optional=True,
    )


def _file(kind: FileKind, teaches: str | None, *uses: str) -> Page:
    return Page(
        key=f"file_{kind}",
        title=f"page.file_{kind}.title",
        template="add/file.html",
        teaches=teaches,
        uses=uses,
        action="page.file.action",
        repeat="file",
        optional=True,
    )


# One page for each card kind (spec 16.2 page 6). A card is one engine question.
CARD_PAGES: tuple[Page, ...] = (
    _card("reuse", "reuse"),
    _card("clean_copy", "staging"),
    _card("seed", "seed"),
    _card("key", "primary key"),
    _card("incremental", "incremental"),
    # A folder, a script variable, a table of another project: each question
    # names its own idea in engine prose, and the page teaches no term.
    _card("other", None),
)

# One page for each kind of file that the add job writes (spec 16.2 page 7).
FILE_PAGES: tuple[Page, ...] = (
    _file("model", None, "model"),
    _file("schema", "data test", "model"),
    _file("sources", "source declaration", "model"),
    _file("seed", None, "seed"),
    # A key of two columns can have a key test and no .yml page: so this page
    # teaches "data test" too, and shows the reminder after the .yml page.
    _file("key_test", "data test", "primary key"),
)

# "Add a new model" (spec 16.2 pages 1 to 8 and 10 to 14). The declaration
# lists each page once. The pages that one person sees come from the work: the
# close page only when the team has a close model, one "sql" page for each
# model, one card page for each question and one file page for each file.
#
# The area page teaches "model", because the add job can be the first job
# that a person opens and the close page names a model. Page 5 ("sql") then
# teaches nothing new, as spec 16.2 says.
ADD_PAGES: tuple[Page, ...] = (
    Page(
        key="paste",
        title="page.paste.title",
        template="add/paste.html",
        action="page.paste.action",
    ),
    # Not "area": the build page "Your development area" has that key.
    Page(
        key="area_pick",
        title="page.area_pick.title",
        template="add/area.html",
        teaches="model",
        action="page.area_pick.action",
    ),
    Page(
        key="close",
        title="page.close.title",
        template="add/close.html",
        teaches="grain",
        uses=("model",),
        action="page.close.action",
        optional=True,
    ),
    BRANCH_PAGE,
    Page(
        key="sql",
        title="page.sql.title",
        template="add/sql.html",
        uses=("model",),
        repeat="model",
    ),
    *CARD_PAGES,
    *FILE_PAGES,
    *BUILD_PAGES,
    *YOUR_TURN_PAGES,
)

# The second segment of a question key ("<stage>.<pass>.<subject>") names its
# pass. A pass that is not here has the page "card_other".
_CARD_KINDS: dict[str, Page] = {
    "reuse": CARD_PAGES[0],
    "clean_copy": CARD_PAGES[1],
    "seed": CARD_PAGES[2],
    "key": CARD_PAGES[3],
    "append": CARD_PAGES[4],
    "merge": CARD_PAGES[4],
}
_FILE_KINDS: dict[str, Page] = {page.key.removeprefix("file_"): page for page in FILE_PAGES}


def card_page(decision_key: str) -> Page:
    """The card page for the question `decision_key`."""
    parts = decision_key.split(".", 2)
    kind = parts[1] if len(parts) > 1 else ""
    return _CARD_KINDS.get(kind, CARD_PAGES[-1])


def file_page(kind: FileKind) -> Page:
    """The file page for a file of `kind`."""
    return _FILE_KINDS[kind]


JOBS: tuple[Job, ...] = (
    Job(key="tour", writes=False, available=True, pages=TOUR_PAGES),
    # The declaration of each page. The guide serves the pages that the work
    # needs (`dbtw.web.guide_add.add_job`).
    Job(key="add", writes=True, available=True, pages=ADD_PAGES),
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
    return _check(job.pages, known, instances=False)


def check_instances(
    instances: Sequence[Page], known: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """The rule of `check_job` over the pages that one person sees, in order.

    A repeated page appears once for each instance. A term that an earlier
    instance taught is taught. A later instance of the same page that teaches
    the term again shows it as a reminder, so it is not a message. A page that
    does not repeat and shows twice is a message.
    """
    return _check(instances, known, instances=True)


def _check(pages: Sequence[Page], known: frozenset[str], *, instances: bool) -> tuple[str, ...]:
    glossary = {term.name for term in GUIDE_TERMS}
    taught = set(known)
    # The page of this job that taught each term. A known term may show again
    # as a reminder.
    teacher: dict[str, Page] = {}
    seen_keys: set[str] = set()
    messages: list[str] = [
        copy.text("guide.check.unknown_known_term", term=term) for term in sorted(known - glossary)
    ]
    for page in pages:
        repeats = instances and page.repeat is not None
        if page.key in seen_keys and not repeats:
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
            earlier = teacher.get(page.teaches)
            # Two optional pages may teach one term: either one can be absent,
            # so each one must be able to teach. When both show, the second
            # shows the reminder.
            alternative = earlier is not None and earlier.optional and page.optional
            again = earlier is not None and repeats and earlier.key == page.key
            if earlier is not None and not (again or alternative):
                messages.append(
                    copy.text("guide.check.taught_twice", page=page.key, term=page.teaches)
                )
            if page.teaches in glossary:
                taught.add(page.teaches)
                teacher.setdefault(page.teaches, page)
            else:
                messages.append(
                    copy.text("guide.check.unknown_term", page=page.key, term=page.teaches)
                )
    return tuple(messages)
