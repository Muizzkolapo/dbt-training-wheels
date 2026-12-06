"""The add job ("Add a new model"): its work, and the pages that one person sees.

The add job is a dynamic job. `ADD_PAGES` declares each page once; the pages
that one person sees come from the work (`instances`): the close page only
when the team has a close model, one "sql" page for each model, one card page
for each question of `cards_by_model`, and one file page for each file of
`preview_files`. A repeated page is one instance for each item. The `n` of a
file page is its index in `preview_files`. The `n` of a sql page or a card
page names its model or card for the life of the work (`guide_cards.number`).
The sql and card pages come in the order of the walk (`guide_cards.walk`).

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

The guide (`dbtw.web.guide`) calls `settle`, `instances`, `add_job`, `gate`,
`page_data`, `post` and `add_turn_text`. It checks the work and the instance
before it calls `page_data` or `post`: both get a work with a session (or the
paste page) and an `n` that names an instance of the page. `gate` keeps the
pages in order: the build pages open after every file is written, the
your-turn pages after a build that passed, and the dashboards page after the
person said on the review page that the pull request is open. The your-turn pages get their
commit message and summary from `add_turn_text`, at each page load.

After the first write, no answer can change a path or the text of a file:
the card pages and the area page are read only, and their POST is refused
(`page.card.locked`, `page.area_pick.locked`). The other POSTs change no
written file: the close page's action changes no answer, the branch page
changes no file (git refuses a switch while the written files are not
committed), a file page writes its own file, and a new paste starts a new
work.

A stale answer (an answer whose question the conversion no longer asks,
`Session.stale_answers`) gives no server error: `settle` drops it before the
page list is made, and the next add page that renders names each dropped
answer once (`page.add.dropped`).

The session reads the project from the map that the guide holds
(`_map_context`), not with its own `dbt parse`. A project that dbt cannot
read is found once, at page load: the guide parses again when a project file
is newer than its map, and a failed parse sends the person to the setup check,
which shows why (`guide._refresh`).
"""

from __future__ import annotations

import functools
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple, get_args

from markupsafe import Markup

from dbtw.core import copy
from dbtw.core.assemble import JinjaInDescriptionError, ProjectChange, built_as
from dbtw.core.assemble.joins import join_notes
from dbtw.core.assemble.reuse import REUSE_KIND
from dbtw.core.context import ProjectContext
from dbtw.core.context.from_map import context_from_map, folder_kinds, is_own
from dbtw.core.dbtresults import RunResults
from dbtw.core.exists import ExistingMeasure, existing_measures
from dbtw.core.gitops import GitError, Reviewed, current_branch
from dbtw.core.guide import (
    ADD_PAGES,
    BUILD_PAGES,
    YOUR_TURN_PAGES,
    FileKind,
    Job,
    Page,
    file_page,
)
from dbtw.core.ingest import ingest
from dbtw.core.naming import MODEL_NAME_MAX
from dbtw.core.projectmap import ProjectMap
from dbtw.core.setup import CheckResult, load_production, read_state_dir
from dbtw.web import guide_build, guide_cards
from dbtw.web.guide_files import (
    PreviewMemo,
    file_data,
    holds_tests,
    is_written,
    post_file,
    preview_files,
)
from dbtw.web.guide_text import say
from dbtw.web.guide_turn import (
    BranchPlan,
    EndTable,
    StartedBranch,
    TurnText,
    branch_plan,
    read_progress,
    start_work_branch,
)
from dbtw.web.state import Session, UnnamedPasteError, end_models, pasted_file_name

if TYPE_CHECKING:
    from dbtw.web.guide import GuideState

_DECLARED: Mapping[str, Page] = {page.key: page for page in ADD_PAGES}
_BUILD = next(page for page in BUILD_PAGES if page.key == "build")
_REVIEW = next(page for page in YOUR_TURN_PAGES if page.key == "review")


@dataclass
class AddWork:
    """The work of one person in the add job.

    `sql_dir` holds the pasted SQL. It is one folder for the life of the
    work, because a question key names the path of its file (see `Session`).
    `session` is None until a paste makes one. `reviews` is keyed by the
    project-relative path; `written` holds the written paths in write order.

    `draft` and `draft_name` are what the paste page shows in its two boxes:
    the last text and file name that the person sent, or the file of
    `dbtw web <sql>`. `area_keys` are the questions that the area page
    answered, so that the next pick replaces those answers. `branch` is the
    branch after the branch page's action. `dropped` holds the stale answers
    that `settle` dropped and no page showed yet. `tool_branch` is the last
    branch that the branch page's action started or renamed. A new paste
    keeps it, so that the next branch page does not leave it empty
    (`guide_turn.start_work_branch`). `seen` holds, in the order
    of the walk, each model whose sql page opened (`("sql", <draft>)`) and
    each card that the person answered on its page (`("card", <key>)`), for
    `guide_cards.walk` and `guide_cards.onward`. `pr_open` is True after the
    person said on the review page that the pull request is open: the tool
    cannot see a pull request, so it keeps only what the person said
    (persona round 6, X2). `named` holds, for "model"
    and "card", each name that got a number, at its number: the `n` of its
    page (`guide_cards.number`). A model is named by its draft
    (`AssembledModel.draft`): an answer that renames it keeps both records.

    `earlier` holds the paths that the earlier pastes of this person wrote
    on the branch `earlier_branch`, each with the text that the tool wrote
    (issue #95). After a failed build the run
    page says "change your SQL and paste it again". That new paste makes the
    same files: they are the person's own work, not files of the team. So a
    write at such a path is not refused, and the models and sources in those
    files are not "your team's" (`_map_context`). A new paste on another
    branch starts with no earlier path (`_keep_earlier`). A file that the
    person changed by hand after the write is not earlier work: the tool
    never writes over a change of the person (`earlier_paths`).
    """

    session: Session | None
    sql_dir: Path
    subject: str = ""
    area: str | None = None
    close: ExistingMeasure | None = None
    close_seen: bool = False
    reviews: dict[str, Reviewed] = field(default_factory=dict)
    written: list[str] = field(default_factory=list)
    draft: str = ""
    draft_name: str = ""
    area_keys: tuple[str, ...] = ()
    branch: StartedBranch | None = None
    dropped: list[str] = field(default_factory=list)
    tool_branch: str | None = None
    pr_open: bool = False
    seen: list[tuple[str, str]] = field(default_factory=list)
    named: dict[str, list[str]] = field(default_factory=dict)
    earlier: dict[str, str] = field(default_factory=dict)
    earlier_branch: str | None = None
    # The project context from the first write on (`guide_files.post_file`).
    frozen: ProjectContext | None = field(default=None, repr=False, compare=False)
    previews: PreviewMemo | None = field(default=None, repr=False, compare=False)

    def earlier_paths(self, project: Path) -> tuple[str, ...]:
        """The earlier paths whose file on disk still has the text that the tool wrote."""
        found: list[str] = []
        for path, text in self.earlier.items():
            try:
                disk = (project / path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if disk == text:
                found.append(path)
        return tuple(found)


def new_work(draft: str = "", draft_name: str = "") -> AddWork:
    """A work with no session, with its own folder for the pasted SQL."""
    folder = Path(tempfile.mkdtemp(prefix="dbtw-paste-"))
    return AddWork(session=None, sql_dir=folder, draft=draft, draft_name=draft_name)


def settle(work: AddWork) -> None:
    """Drop the stale answers of the work.

    Called before the page list is made, at each request. A dropped answer is
    kept in `work.dropped` until a page names it.
    """
    if work.session is None or not work.session.answers:
        return
    work.dropped.extend(work.session.drop_stale_answers())


def take_dropped(work: AddWork) -> tuple[str, ...]:
    """The dropped answers that no page showed yet. A page shows them once."""
    dropped = tuple(work.dropped)
    work.dropped.clear()
    return dropped


def instances(work: AddWork | None) -> list[tuple[Page, int]]:
    """The pages that one person sees, in order, each with its `n`.

    `n` is 0 for a page that does not repeat. With no work or no session, the
    list stops after the area page: the later pages need the SQL. Call
    `settle` first, so that no answer is stale here.
    """
    shown: list[tuple[Page, int]] = [(_DECLARED["paste"], 0), (_DECLARED["area_pick"], 0)]
    if work is None or work.session is None:
        return shown
    change = work.session.current()
    if work.close is not None:
        shown.append((_DECLARED["close"], 0))
    shown.append((_DECLARED["branch"], 0))
    shown.extend(guide_cards.walk(work, change))
    shown.extend((file_page(item.kind), n) for n, item in enumerate(preview_files(work)))
    shown.extend((page, 0) for page in (*BUILD_PAGES, *YOUR_TURN_PAGES))
    return shown


def teaches(work: AddWork | None, page: Page, n: int) -> str | None:
    """The term that instance `n` of `page` teaches.

    The .yml page of a model teaches "data test" only when its file holds a
    test (persona round 5, V5: a file with no test reminded the person of
    the term). Every other page teaches its declared term.
    """
    if page.key != "file_schema" or work is None or work.session is None:
        return page.teaches
    return page.teaches if holds_tests(preview_files(work)[n]) else None


def add_job(work: AddWork | None) -> Job:
    """The add job of `work`: its distinct pages in order, what its build selects,
    and the models whose first rows the build page shows.

    The build selects each model and seed whose file is written: the tool
    wrote it, and the file is on disk, as the tool wrote it or changed by the
    person (`is_written`). After a build that passed, the build page shows
    the first rows of each end model that dbt makes a table or a view for
    (`end_tables`): no seed, and no model that another model of the work reads.
    """
    pages = tuple(dict.fromkeys(page for page, _n in instances(work)))
    select: tuple[str, ...] = ()
    if work is not None and work.session is not None:
        select = tuple(
            PurePosixPath(item.path).stem
            for item in preview_files(work)
            if item.kind in ("model", "seed")
            and is_written(work, item)
            and PurePosixPath(item.path).suffix in (".sql", ".csv")
        )
    sample = tuple(table.name for table in end_tables(work))
    return Job(
        key="add", writes=True, available=True, pages=pages, build_select=select, sample=sample
    )


def _all_written(work: AddWork) -> bool:
    return all(is_written(work, item) for item in preview_files(work))


def _passed(state: GuideState) -> RunResults | None:
    """The last build of the add job, when it passed with the current map and target."""
    assert state.project_map is not None and state.target is not None
    return guide_build.passed(state.builds, "add", state.project_map.parsed_at, state.target)


def gate(
    work: AddWork, shown: Sequence[tuple[Page, int]], at: int, state: GuideState
) -> int | None:
    """The place in `shown` that the guide opens in place of instance `at`, or None.

    The add pages open only in order. Six rules, in this order:

    0. Until the branch page's action (`work.branch`), every instance after
       the branch page is locked.
    1. While the close page shows and the person did not click its action
       (`work.close_seen`), every instance after the close page is locked.
    2. Every instance after the first card with no answer is locked
       (`guide_cards.first_open`).
    3. While a file is not written, every instance after the file pages (the
       build pages and the your-turn pages) is locked. The guide opens the
       first file that is not written. The file pages stay open: the person
       can read each file before the writes, which go in order (`post_file`).
       A written file that the person changed by hand is written
       (`is_written`): the build builds it. A written file that the person
       deleted is not written.
    4. Until a build of the add job passed (`guide_build.passed`), every
       instance after the build page is locked (spec 7.10.3: "Next is
       disabled until the build ran").
    5. Until the person says on the review page that the pull request is
       open (`work.pr_open`), every instance after the review page is
       locked (persona round 6, X2).
    """
    if work.session is None:
        return None  # the list stops after the area page (`instances`)
    if work.branch is None:
        branch = shown.index((_DECLARED["branch"], 0))
        if at > branch:
            return branch
    if work.close is not None and not work.close_seen:
        close = shown.index((_DECLARED["close"], 0))
        if at > close:
            return close
    card = guide_cards.first_open(work, shown)
    if card is not None and at > card:
        return card
    files = [place for place, (page, _n) in enumerate(shown) if page.repeat == "file"]
    if files and at > files[-1] and not _all_written(work):
        items = preview_files(work)
        return next(place for place in files if not is_written(work, items[shown[place][1]]))
    build = shown.index((_BUILD, 0))
    if at > build and _passed(state) is None:
        return build
    review = shown.index((_REVIEW, 0))
    if at > review and not work.pr_open:
        return review
    return None


def add_turn_text(work: AddWork, state: GuideState) -> TurnText | None:
    """The commit message and the pull request summary of the work, or None.

    None until every file of the work is written. The guide asks for it at
    each load of a your-turn page, so the build line follows the latest
    build. The summary lines, in order: each new model with its folder, each
    seed with its folder, the sources file and each team file that declares
    its source, each team model that the work reuses with each CAUTION of
    its reuse question, each note of the join check of each model, each key
    test, then the 14.3 key line for each model whose key is not known (it
    names its model: persona round 4, U6), the build result, and the close
    team model of the area page. Each line comes from the work's decisions
    and files (persona round 3, T8). The build line says "passed" only for a
    build that passed; it claims no other check.
    """
    session = work.session
    if session is None or not _all_written(work):
        return None
    view = session.view()
    change = view.change
    lines = [
        copy.text("add.summary.model", model=model.name, folder=_folder(model.path))
        for model in change.models
    ]
    lines += [
        copy.text("add.summary.seed", seed=seed.name, folder=_folder(seed.path))
        for seed in change.seeds
    ]
    lines += _sources_lines(work, change, view.context)
    lines += _reuse_lines(change)
    lines += [
        copy.text("add.summary.join", model=model.name, note=note)
        for model in change.models
        for note in join_notes(change, model.name)
    ]
    lines += _key_test_lines(change)
    lines += [copy.text("add.summary.key_unknown", model=name) for name in change.key_unknown]
    results = _passed(state)
    if results is None:
        lines.append(copy.text("add.summary.not_built"))
    else:
        built = {"built": str(results.built), "passed": str(results.passed)}
        lines.append(copy.text(copy.count_key("add.summary.built", results.passed), **built))
    if work.close is not None:
        close = {"model": work.close.model, "measure": work.close.measure}
        lines.append(copy.text("add.summary.close", **close))
    models = ", ".join(model.name for model in change.models)
    return TurnText(
        copy.text("add.commit_message", models=models),
        tuple(lines),
        copy.text("add.change_message", models=models),
    )


def _sources_lines(work: AddWork, change: ProjectChange, ctx: ProjectContext) -> list[str]:
    """The sources file that the work writes, and the team file of each source it extends.

    The team file is the one that the file's own comment names (`emit`):
    each `.yml` file of the project that declares a source of the change.
    """
    # `preview_files` refuses a change with more than one sources file.
    path = next((item.path for item in preview_files(work) if item.kind == "sources"), None)
    if path is None:
        return []
    lines = [copy.text("add.summary.sources", path=path)]
    for source in sorted({entry.source_name for entry in change.sources}):
        files = sorted(
            {found.declared_in for found in ctx.existing_sources if found.source_name == source}
        )
        if files:
            lines.append(
                copy.text("add.summary.sources.team", source=source, files=", ".join(files))
            )
    return lines


def _reuse_lines(change: ProjectChange) -> list[str]:
    """Each accepted reuse question: the model, the team model, and each difference to check.

    The differences are the engine's own words for what stays true once the
    reuse is taken (`Option.after`): the CAUTION lines of the card name the
    step, and the reuse removed it. A difference in a column that the model
    does not read is not there (persona round 5, V4).
    """
    lines: list[str] = []
    for decision in change.decisions:
        if not decision.key.startswith(f"assemble.{REUSE_KIND}."):
            continue
        taken = next(
            (o for o in decision.options if o.label == decision.chosen and o.team_model), None
        )
        if taken is None or decision.model is None:
            continue
        lines.append(copy.text("add.summary.reuse", model=decision.model, team=taken.team_model))
        lines += [copy.text("add.summary.reuse.caution", caution=line) for line in taken.after]
    return lines


def _key_test_lines(change: ProjectChange) -> list[str]:
    """One line for each key test of the work: a `unique` test of one column, a
    `unique_combination_of_columns` test, or a key test file (`SingularKeyTest`).
    A line says that no key column is empty only when a test checks it."""
    lines: list[str] = []
    not_null = {(t.model, t.column) for t in change.tests if t.test == "not_null"}
    for test in change.tests:
        if test.test == "unique":
            keys: tuple[str, ...] = (test.column,)
        elif test.test == "unique_combination_of_columns":
            keys = test.columns
        else:
            continue
        # The line says "no empty key column" only when a not_null test
        # checks each key column (persona round 6, X3).
        full = all((test.model, key) in not_null for key in keys)
        lines.append(
            copy.text(
                "add.summary.key_test" if full else "add.summary.key_test.repeats",
                model=test.model,
                columns=" and ".join(keys),
            )
        )
    lines += [
        copy.text(
            "add.summary.key_test.file",
            path=key_test.path,
            model=key_test.model,
            columns=" and ".join(key_test.columns),
        )
        for key_test in change.singular_tests
    ]
    return lines


def has_join_notes(work: AddWork | None) -> bool:
    """True when a model of the work has a note of the join check (`assemble.joins`)."""
    if work is None or work.session is None:
        return False
    change = work.session.view().change
    return any(join_notes(change, model.name) for model in change.models)


def turn_paths(work: AddWork | None) -> tuple[str, ...]:
    """The files that the your-turn pages ask git about: the written files.

    Empty until every file of the work is written, as `add_turn_text` is: a
    commit of some of the files is not the commit of the work.
    """
    if work is None or work.session is None or not _all_written(work):
        return ()
    return tuple(work.written)


# The object that dbt makes for each materialization that a dashboard can
# read. dbt makes a view when no config and no folder default sets one. An
# ephemeral model makes no object, so a dashboard cannot read it.
_OBJECT: Mapping[str | None, Literal["table", "view"]] = {
    "table": "table",
    "incremental": "table",
    "view": "view",
    None: "view",
}


def end_tables(work: AddWork | None) -> tuple[EndTable, ...]:
    """The end models of the work, each as the table or the view that dbt makes for it.

    A dashboard reads the end models: no other model of the work reads them
    (`state.end_models`, the models that `Session.purpose` describes).
    Empty until every file of the work is written, as `turn_paths` is.
    """
    if work is None or work.session is None or not _all_written(work):
        return ()
    view = work.session.view()
    ends = set(end_models(view.change))
    tables: list[EndTable] = []
    for model in view.change.models:
        kind = _OBJECT.get(built_as(model, view.context)) if model.name in ends else None
        if kind is not None:
            tables.append(EndTable(model.name, _folder(model.path), kind))
    return tuple(tables)


def _folder(path: str) -> str:
    return str(PurePosixPath(path).parent)


DataFn = Callable[[AddWork, int, "GuideState"], dict[str, object]]
PostFn = Callable[[AddWork, int, "GuideState", Mapping[str, str]], Markup | None]


class AddHandler(NamedTuple):
    data: DataFn | None = None
    post: PostFn | None = None


# ---------------------------------------------------------------- paste

_DEFAULT_NAME = "pasted"
# The largest paste, in bytes of UTF-8. A conversion of 2 MB took 42 s.
MAX_PASTE = 256 * 1024
# The longest file name. A longer name can be longer than the disk allows.
MAX_NAME = MODEL_NAME_MAX


def _paste_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    # Until a paste makes a session, the next page does not open (`_here`).
    waits = work.session is None
    return {"draft": work.draft, "draft_name": work.draft_name, "pending": waits, "blocked": waits}


def _clear(work: AddWork) -> None:
    """End the old work: a new paste starts again (spec 6.4.4 records go too).

    `tool_branch` stays: the branch is in git, and the next branch page uses it.
    The written paths go to `earlier`, with the branch of the old work.
    """
    if work.written and work.branch is not None:
        if work.earlier_branch != work.branch.name:
            work.earlier = {}
        work.earlier_branch = work.branch.name
        for path in work.written:
            if path in work.reviews:
                work.earlier[path] = work.reviews[path].content
    work.session = None
    work.subject = ""
    work.area = None
    work.close = None
    work.close_seen = False
    work.reviews.clear()
    work.written.clear()
    work.area_keys = ()
    work.branch = None
    work.pr_open = False
    work.dropped.clear()
    work.seen.clear()
    work.named.clear()
    work.frozen = None


def _keep_earlier(work: AddWork, state: GuideState) -> None:
    """Forget the earlier paths when the person is not on the branch that they were written on.

    On another branch a file at such a path is not the person's earlier
    work, so the add job must refuse to write over it again.
    """
    if not work.earlier:
        return
    try:
        here = current_branch(state.project, state.run)
    except GitError:
        here = None
    if here is None or here != work.earlier_branch:
        work.earlier = {}
        work.earlier_branch = None


def _post_paste(work: AddWork, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Read the pasted SQL and make the session, or refuse.

    Each paste ends the old work first, so a refused paste leaves no session.
    The refusals: no text, text over `MAX_PASTE` bytes, a file name that
    cannot name a model or is longer than `MAX_NAME`, no statement (only
    comments), SQL nested deeper than the parser can read, and a conversion
    with no model (each tier-1 reason of the engine).
    """
    text = form.get("sql", "")
    name = form.get("name", "")
    work.draft, work.draft_name = text, name
    _clear(work)
    _keep_earlier(work, state)
    if not text.strip():
        return say("page.paste.empty")
    if len(text.encode("utf-8")) > MAX_PASTE:
        return say("page.paste.too_large", size=str(MAX_PASTE // 1024))
    if len(name.strip()) > MAX_NAME:
        return say("page.paste.bad_name")
    try:
        file_name = pasted_file_name(name.strip() or _DEFAULT_NAME)
    except UnnamedPasteError:
        return say("page.paste.bad_name")
    for old in work.sql_dir.iterdir():
        old.unlink()
    (work.sql_dir / file_name).write_text(text, encoding="utf-8")
    session = Session(
        project=state.project,
        sql=work.sql_dir,
        dialect=state.dialect,
        read_context=lambda _root: _map_context(state),
    )
    # The parser and the passes walk the SQL tree with recursion. SQL with
    # brackets inside brackets hundreds of levels deep is more than Python's
    # stack allows: that is a limit of the input, and the page says so.
    try:
        if not ingest(work.sql_dir).statements:
            return say("page.paste.no_statement")
        change = session.current()
    except RecursionError:
        return say("page.paste.too_deep")
    if not change.models:
        return _no_model(change)
    # Every add page lists the file pages. A work whose files cannot be made
    # would give the same error on each later page, so the error ends it here.
    work.session = session
    try:
        preview_files(work)
    except BaseException:
        work.session = None
        raise
    return None


def _map_context(state: GuideState) -> ProjectContext:
    """The context of the project, from the map that the guide holds.

    The guide checks the map at each page load and parses again when a project
    file is newer (`guide._refresh`), so the map is current here. From the
    first write on, the work keeps the context of that moment (`work.frozen`):
    the map after a write holds the tool's own files.
    """
    if state.add is not None and state.add.frozen is not None:
        return state.add.frozen
    assert state.project_map is not None
    project_map = state.project_map
    if state.add is not None and state.add.earlier:
        project_map = without_files(project_map, state.add.earlier_paths(state.project))
    return context_from_map(project_map, _production_map(state.project))


def without_files(project_map: ProjectMap, paths: Sequence[str]) -> ProjectMap:
    """`project_map` without the nodes of the files at `paths`, and the nodes that depend on them.

    The files are the person's earlier work on this branch (`AddWork.earlier`).
    A node is in such a file when its path is the file, or, for a source,
    when the file declares it. A node that reads one of them (a model, or
    the data test of a model) is earlier work too: no file of the team can
    read a model that only this branch has.
    """
    gone = set(paths)
    dropped = {
        unique_id
        for unique_id, node in project_map.nodes.items()
        if node.path in gone or node.declared_in in gone
    }
    if not dropped:
        return project_map
    grew = True
    while grew:
        more = {
            unique_id
            for unique_id, node in project_map.nodes.items()
            if unique_id not in dropped
            and (dropped.intersection(node.parents) or node.attached_to in dropped)
        }
        dropped |= more
        grew = bool(more)
    nodes = {
        unique_id: node for unique_id, node in project_map.nodes.items() if unique_id not in dropped
    }
    return replace(project_map, nodes=nodes)


def _production_map(project: Path) -> ProjectMap | None:
    """The production map that the setup check saved, or None when it has none.

    Read again only when manifest.json changes: a big team project has a big
    map, and the context is made on each page load.
    """
    folder = read_state_dir(project)
    manifest = None if folder is None else folder / "manifest.json"
    try:
        stamp = manifest.stat().st_mtime_ns if manifest is not None else 0
    except OSError:
        return None
    return _read_production(project, manifest, stamp)


@functools.lru_cache(maxsize=4)
def _read_production(project: Path, manifest: Path | None, stamp: int) -> ProjectMap | None:
    """`load_production` of `project`, kept for one manifest file and time (`stamp`)."""
    del manifest, stamp  # the key of the cache only
    saved = load_production(project)
    return None if isinstance(saved, CheckResult) else saved[1]


def _no_model(change: ProjectChange) -> Markup:
    """The refusal of a paste with no model, and each reason of the engine.

    The reasons are the tier-1 Decisions, and the reason of each statement
    that the engine leaves pending (a statement that does not parse, or that
    dbt has no way to do): that reason is on the statement, not on a Decision.
    """
    reasons = [decision.reason for decision in change.decisions if decision.tier == 1]
    reasons += [statement.reason for _index, statement in change.pending]
    return say("page.paste.no_model") + guide_cards.reason_spans(reasons)


# ---------------------------------------------------------------- area

_UNKNOWN = "unknown"
_SUBJECT_LENGTH = 80


def _end_folders(state: GuideState) -> list[str]:
    """The folders where the team keeps the models that the dashboards read, in path order.

    Spec 6.6.3. Such a model reads a model, a source or a seed, and no model
    reads it: it is the end of a chain. The folders are the team folders
    that hold one (issue #97). The kind of a folder is a vote of all its
    models, so it can miss them: on SOMA-B2B-SaaS the folders of models that
    read nothing were "end" folders, and the metric folders, which hold the
    cubes that end each chain, were "middle" folders. A project with no such
    model gets its end folders by kind, as before.
    """
    project_map = state.project_map
    assert project_map is not None
    kinds = folder_kinds(project_map)
    nodes = project_map.nodes
    found: set[str] = set()
    for node in nodes.values():
        if node.kind != "model" or node.path is None or not is_own(project_map, node):
            continue
        reads = any(
            nodes[uid].kind in ("model", "source", "seed") for uid in node.parents if uid in nodes
        )
        read = any(nodes[uid].kind == "model" for uid in node.children if uid in nodes)
        if not reads or read:
            continue
        parents = PurePosixPath(node.path).parents
        layers = [path for path in kinds if PurePosixPath(path) in parents]
        if layers:
            found.add(max(layers, key=len))
    if found:
        return sorted(found)
    return sorted(path for path, kind in kinds.items() if kind == "end")


def _offers_area(work: AddWork, state: GuideState) -> bool:
    """True when the area that the person selects decides the folder of a model.

    The area is for end models (spec 6.6.3). The engine places a model that
    reads one raw table and no model in the team's folder for clean-up models
    (6.6.1, 6.6.2), and a model that models of the script read as a middle
    model: no area moves them. So the area page offers the end folders only
    when one of these is true:

    1. A folder question of the engine (`assemble.layer.<model>`) offers an
       end folder. `_post_area` answers it with the area.
    2. The team has one end folder, and a model of the script goes in it.
       The engine asks nothing (there is no second folder), and that one
       folder is the only area that the page offers.

    Else the page says where each model goes and offers no folder.
    """
    assert work.session is not None
    ends = _end_folders(state)
    view = work.session.view()
    answers = {f"folder:{folder}" for folder in ends}
    for question in view.questions:
        offered = {option.answer_id for option in question.options}
        if question.key.startswith("assemble.layer.") and offered & answers:
            return True
    if len(ends) != 1:
        return False
    end = PurePosixPath(ends[0])
    return any(end in PurePosixPath(m.path).parents for m in view.change.models)


def _area_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    assert state.project_map is not None and work.session is not None
    offers = _offers_area(work, state)
    purposes = {folder.path: folder.purpose for folder in state.project_map.folders}
    folders = [(path, purposes.get(path)) for path in _end_folders(state)] if offers else []
    chosen = work.area if work.area is not None else (_UNKNOWN if work.subject else None)
    placed = [] if offers else [(m.name, _folder(m.path)) for m in work.session.current().models]
    return {
        "offers": offers,
        "folders": folders,
        "placed": placed,
        "chosen": chosen,
        "subject": work.subject,
        "unknown": _UNKNOWN,
        # After the first write the page is read only (`_post_area`).
        "locked": bool(work.written),
        "tool_picks": _tool_picks(work, state) if work.written else [],
        # Until the area page has a purpose, the next page does not open (`_here`).
        "pending": not work.subject,
        "blocked": not work.subject,
    }


def _post_area(work: AddWork, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Keep what the work is for, and answer the folder question of the end model.

    The area page owns its answers: a new pick first takes back the answers
    of the last pick. "I do not know" answers nothing, and the engine's own
    folder stands. Then the tool looks for a team model that is close.

    The purpose is the description of each end model (`Session.purpose`),
    on one line. A purpose that dbt would run as code (Jinja other than a
    `doc()` reference) is refused with the reason of the engine.

    When the page offers no area (`_offers_area`), the form sends only the
    purpose. An area sent then is refused with `page.area_pick.not_offered`:
    the tool would not use it.

    After the first write (`work.written` is not empty) the area is fixed, as
    the card answers are (`guide_cards.post_card`): a written file came from
    it. A new area would move the model to a second path, and the first file
    would stay on disk as a second model of the same name. The POST is
    refused with `page.area_pick.locked`.
    """
    if work.written:
        return say("page.area_pick.locked")
    # The purpose is the description of the end model: one line, as typed.
    subject = " ".join(form.get("subject", "").split())
    if _offers_area(work, state):
        area = form.get("area", "")
        if area != _UNKNOWN and area not in _end_folders(state):
            return say("page.area_pick.no_area")
    elif "area" in form:
        return say("page.area_pick.not_offered")
    else:
        area = _UNKNOWN
    if not subject:
        return say("page.area_pick.no_subject")
    if len(subject) > _SUBJECT_LENGTH:
        return say("page.area_pick.long_subject")
    session = work.session
    assert session is not None
    try:
        replace(session, purpose=subject).current()
    except JinjaInDescriptionError as refusal:
        return guide_cards.reason_spans([str(refusal)])
    for key in work.area_keys:
        session.answers.pop(key, None)
        session.removed_by.pop(key, None)
    work.area_keys = ()
    if area != _UNKNOWN:
        answer = f"folder:{area}"
        for question in session.view().questions:
            offered = (option.answer_id for option in question.options)
            if question.key.startswith("assemble.layer.") and answer in offered:
                session.answer(question.key, answer)
                work.area_keys += (question.key,)
    work.session = session = replace(session, purpose=subject)
    view = session.view()
    work.area = None if area == _UNKNOWN else area
    work.subject = subject
    work.close = next(iter(existing_measures(view.change, view.context)), None)
    work.close_seen = False
    return None


def tool_folders(change: ProjectChange) -> list[str]:
    """The folder of each end model of `change` (`state.end_models`)."""
    ends = set(end_models(change))
    folders = [str(PurePosixPath(m.path).parent) for m in change.models if m.name in ends]
    return list(dict.fromkeys(folders))


def _tool_picks(work: AddWork, state: GuideState) -> list[str]:
    """The folders that the tool uses, when the person selected "I do not know".

    Empty when the person selected an area, and when the area page offered
    none: that page said where each model goes.
    """
    if work.area is not None or not _offers_area(work, state):
        return []
    assert work.session is not None
    return tool_folders(work.session.current())


# ---------------------------------------------------------------- close


def _close_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    picks = _tool_picks(work, state)
    # Until the action, the next page does not open (`gate`).
    waits = not work.close_seen
    return {
        "close": work.close,
        "seen": work.close_seen,
        "tool_picks": picks,
        "pending": waits,
        "blocked": waits,
    }


def _post_close(work: AddWork, n: int, state: GuideState, form: Mapping[str, str]) -> Markup | None:
    """Build a new model: the work goes on, and the summary names the close model.

    The action changes no file and no answer. It opens the pages after the
    close page (`gate`). A new area pick asks the close page again.
    """
    work.close_seen = True
    return None


# ---------------------------------------------------------------- branch


def _first_model(work: AddWork) -> str:
    """The name of the first model of the work. The branch name uses it when
    the purpose has no ASCII letter or digit (`gitops.branch_slug`)."""
    assert work.session is not None
    return work.session.current().models[0].name


def _branch_data(work: AddWork, n: int, state: GuideState) -> dict[str, object]:
    plan: BranchPlan = branch_plan(
        state.project,
        state.run,
        "add",
        work.subject,
        work.branch,
        state.default_branch,
        _first_model(work),
        work.tool_branch,
    )
    # Until the action, the next page does not open (`gate`): Next is plain
    # and has no link, and the page action is the one primary button.
    waits = work.branch is None
    return {
        "plan": plan,
        "tool_picks": _tool_picks(work, state),
        "pending": waits,
        "blocked": waits,
    }


def _post_branch(
    work: AddWork, n: int, state: GuideState, form: Mapping[str, str]
) -> Markup | None:
    """Start the branch, or keep the open branch of the tool. A git error is the refusal.

    A branch that the action started or renamed (it ran commands) becomes
    `work.tool_branch`.
    """
    if work.branch is not None:
        return None
    try:
        work.branch = start_work_branch(
            state.project,
            state.run,
            "add",
            work.subject,
            state.default_branch,
            _first_model(work),
            work.tool_branch,
        )
    except GitError as exc:
        return say(exc.key, None, **exc.values)
    if work.branch.commands:
        work.tool_branch = work.branch.name
    return None


# ---------------------------------------------------------------- review


def review_data(work: AddWork) -> dict[str, object]:
    """What the review page adds to its your-turn data: the answer of the person.

    Until the person says that the pull request is open, the action is the
    one primary button and Next is plain, with no link (`gate`, rule 5).
    """
    waits = not work.pr_open
    return {"opened": work.pr_open, "pending": waits, "blocked": waits}


def _post_review(
    work: AddWork, n: int, state: GuideState, form: Mapping[str, str]
) -> Markup | None:
    """Keep the answer "I opened the pull request" (persona round 6, X2).

    The tool cannot see a pull request, and calls no git site. It can see
    the push: a pull request needs the branch on the git site, so the answer
    is refused until git shows the commit of the work at the branch of the
    same name on origin (`TurnProgress.pushed`).
    """
    try:
        progress = read_progress(state.project, state.run, turn_paths(work))
    except GitError as exc:
        return say(exc.key, None, **exc.values)
    if not progress.pushed:
        return say("page.turn.review.not_pushed")
    work.pr_open = True
    return None


# Page key -> its data and its POST. The review page has a POST and no data
# function: its data is the data of the your-turn pages (`guide_turn`), with
# `review_data`.
HANDLERS: dict[str, AddHandler] = {
    "paste": AddHandler(_paste_data, _post_paste),
    "area_pick": AddHandler(_area_data, _post_area),
    "close": AddHandler(_close_data, _post_close),
    "branch": AddHandler(_branch_data, _post_branch),
    "review": AddHandler(None, _post_review),
    **{file_page(kind).key: AddHandler(file_data, post_file) for kind in get_args(FileKind)},
    "sql": AddHandler(guide_cards.sql_data),
    **{
        page.key: AddHandler(guide_cards.card_data, guide_cards.post_card)
        for page in ADD_PAGES
        if page.repeat == "card"
    },
}


def has_data(page: Page) -> bool:
    """True when `page` has a data function of the add job."""
    handler = HANDLERS.get(page.key)
    return handler is not None and handler.data is not None


def page_data(page: Page, n: int, state: GuideState) -> dict[str, object]:
    """The template variables of the add page `page`, instance `n`."""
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
