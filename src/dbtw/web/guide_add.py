"""The add job ("Add a new model"): its work, and the pages that one person sees.

The add job is a dynamic job. `ADD_PAGES` declares each page once; the pages
that one person sees come from the work (`instances`): the close page only
when the team has a close model, one "sql" page for each model, one card page
for each question of `cards_by_model`, and one file page for each file of
`preview_files`. A repeated page is one instance for each item, with `n` its
index among the items of its kind (models, cards or files).

`HANDLERS` is the one table that connects a page to its code. Its shape:

    HANDLERS: dict[str, AddHandler]          # key: `Page.key`
    AddHandler(data: DataFn | None, post: PostFn | None)
    DataFn = (work: AddWork, n: int, state: GuideState) -> dict[str, object]
    PostFn = (work: AddWork, n: int, state: GuideState, form: Mapping[str, str])
             -> Markup | None

`data` gives the template variables of an `add/` page. A page with no entry,
or with no `data`, renders with no variables of its own. `post` handles the
POST of the page: it returns None when the action is done (the guide then
goes to the next instance), or the copy text of a refusal (the guide renders
the same page with it as `problem`). A page with no `post` refuses a POST with
404. Each later task adds its own entries, with the functions in its own
module: `guide_add` (paste, area_pick, close, branch), `guide_cards` (sql and
the card pages), `guide_files` (the file pages).

The guide (`dbtw.web.guide`) calls `instances`, `add_job`, `page_data` and
`post`. It checks the work and the instance before it calls `page_data` or
`post`: both get a work with a session (or the paste page) and an `n` that
names an instance of the page.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from markupsafe import Markup

from dbtw.core.assemble.cards import cards_by_model
from dbtw.core.exists import ExistingMeasure
from dbtw.core.gitops import Reviewed
from dbtw.core.guide import (
    ADD_PAGES,
    BUILD_PAGES,
    YOUR_TURN_PAGES,
    FileKind,
    Job,
    Page,
    card_page,
    file_page,
)
from dbtw.web.state import Session

if TYPE_CHECKING:
    from dbtw.web.guide import GuideState

_DECLARED: Mapping[str, Page] = {page.key: page for page in ADD_PAGES}


@dataclass
class AddWork:
    """The work of one person in the add job.

    `sql_dir` holds the pasted SQL. It is one folder for the life of the
    work, because a question key names the path of its file (see `Session`).
    `session` is None until a paste makes one. `reviews` is keyed by the
    project-relative path; `written` holds the written paths in write order.
    """

    session: Session | None
    sql_dir: Path
    subject: str = ""
    area: str | None = None
    close: ExistingMeasure | None = None
    close_seen: bool = False
    reviews: dict[str, Reviewed] = field(default_factory=dict)
    written: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PreviewFile:
    """One file that the change writes: its project path, its kind and its text."""

    path: str
    kind: FileKind
    content: str


def preview_files(work: AddWork) -> tuple[PreviewFile, ...]:
    """The files that the change of `work` writes, in page order.

    Task 6 of S4c makes them with `emit(preview=True)`. Until then the add
    job has no file page.
    """
    del work
    return ()


def instances(work: AddWork | None) -> list[tuple[Page, int]]:
    """The pages that one person sees, in order, each with its `n`.

    `n` is 0 for a page that does not repeat. With no work or no session, the
    list stops after the area page: the later pages need the SQL.
    """
    shown: list[tuple[Page, int]] = [(_DECLARED["paste"], 0), (_DECLARED["area_pick"], 0)]
    if work is None or work.session is None:
        return shown
    if work.close is not None:
        shown.append((_DECLARED["close"], 0))
    shown.append((_DECLARED["branch"], 0))
    change = work.session.current()
    shown.extend((_DECLARED["sql"], n) for n in range(len(change.models)))
    cards = [decision for _model, group in cards_by_model(change) for decision in group]
    shown.extend((card_page(decision.key), n) for n, decision in enumerate(cards))
    shown.extend((file_page(item.kind), n) for n, item in enumerate(preview_files(work)))
    shown.extend((page, 0) for page in (*BUILD_PAGES, *YOUR_TURN_PAGES))
    return shown


def add_job(work: AddWork | None) -> Job:
    """The add job of `work`: its distinct pages in order, and what its build selects.

    The build selects each model and seed whose file is written.
    """
    pages = tuple(dict.fromkeys(page for page, _n in instances(work)))
    select: tuple[str, ...] = ()
    if work is not None and work.session is not None:
        select = tuple(
            PurePosixPath(item.path).stem
            for item in preview_files(work)
            if item.kind in ("model", "seed")
            and item.path in work.written
            and PurePosixPath(item.path).suffix in (".sql", ".csv")
        )
    return Job(key="add", writes=True, available=True, pages=pages, build_select=select)


DataFn = Callable[[AddWork, int, "GuideState"], dict[str, object]]
PostFn = Callable[[AddWork, int, "GuideState", Mapping[str, str]], Markup | None]


class AddHandler(NamedTuple):
    data: DataFn | None = None
    post: PostFn | None = None


# Page key -> its data and its POST. Tasks 4, 5 and 6 of S4c fill it.
HANDLERS: dict[str, AddHandler] = {}


def page_data(page: Page, n: int, state: GuideState) -> dict[str, object]:
    """The template variables of the `add/` page `page`, instance `n`."""
    handler = HANDLERS.get(page.key)
    if handler is None or handler.data is None:
        return {}
    assert state.add is not None
    return handler.data(state.add, n, state)


def has_post(page: Page) -> bool:
    """True when `page` has a POST handler."""
    handler = HANDLERS.get(page.key)
    return handler is not None and handler.post is not None


def post(page: Page, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Run the POST of `page`, instance `n`. The caller checks `has_post` first."""
    handler = HANDLERS[page.key]
    assert handler.post is not None and state.add is not None
    return handler.post(state.add, n, state, form)
