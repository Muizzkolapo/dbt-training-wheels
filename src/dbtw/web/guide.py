"""The guide at `/guide/`: the setup check, the home screen and the job pages.

The data of the tour, your-turn and build pages comes from `guide_tour`,
`guide_turn` and `guide_build`; the add job's pages and data come from
`guide_add` (also the data of the branch page, which the add job shares with
the other writing jobs). "Build now" is the POST of a build page. An add page
has its own POST (`POST /guide/add/<page>`), which `guide_add.post` handles.
The rule for a session that fails (a stale answer, a project that cannot be
read) is in `guide_add`.

A page that repeats (`Page.repeat`) shows once for each item, at
`/guide/<job>/<page>?n=<i>`. The rail shows one step for each distinct page
(`_rail`). The page counter names the rail step and, on a step of several
pages, the place of the page in that step (`Counter`, spec 16.1.8). An `n`
that names no instance of the page is 404, and so is any `n` that is not in
its one form (`_index`).

`GuideState` is the one mutable guide object, kept as
`app.config["dbtw_guide"]` (`dbtw.web.app.create_app`).

Every sentence on a guide page comes from `dbtw.core.copy` (in an element
with `data-copy`), from the glossary (`data-term`), is project data
(`data-project`), or is engine prose (`data-engine`, a `Decision` field).
The templates write no sentence of their own.

Known terms: a term is known when this server session showed it, or when the
progress record says the person saw it `FULL_SHOWINGS` times and `--no-remember`
is off. The guide reads the progress record. It does not write it in S1.
"""

from __future__ import annotations

import dataclasses
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from markupsafe import Markup
from werkzeug.wrappers.response import Response

from dbtw.core import copy
from dbtw.core.dbtrun import Runner, find_dbt
from dbtw.core.gitops import (
    BranchState,
    Change,
    ChangeKind,
    GitError,
    Remote,
    branch_state,
    commits_ahead,
    files_at,
    in_head,
    local_default_branch,
    origin_urls,
    remote_is_folder,
    remote_state,
    team_ref,
)
from dbtw.core.guide import JOBS, Job, Page
from dbtw.core.profiles import (
    ProfilesNotFoundError,
    ProjectProfileMissingError,
    SettingsFileError,
    Target,
    list_targets,
)
from dbtw.core.progress import FULL_SHOWINGS, load_progress
from dbtw.core.projectmap import ProjectMap, is_stale, load_map
from dbtw.core.rules import tour_rules
from dbtw.core.setup import (
    NotAGitRepositoryError,
    StateFolderError,
    StateIsTargetError,
    StateWriteError,
    TargetPathError,
    parse_project,
    production_refusal,
    project_manifest,
    run_setup,
    save_state_dir,
)
from dbtw.core.teach import GUIDE_TERMS, Term
from dbtw.web import guide_add, guide_cards
from dbtw.web.guide_add import AddWork
from dbtw.web.guide_build import Builds, Problem, build_data, build_now
from dbtw.web.guide_text import code_spans
from dbtw.web.guide_text import say as _say
from dbtw.web.guide_tour import tour_data
from dbtw.web.guide_turn import (
    DefaultBranch,
    TurnProgress,
    TurnText,
    change_commands,
    production_places,
    turn_data,
    turn_progress,
)

_TERMS: Mapping[str, Term] = {term.name: term for term in GUIDE_TERMS}


@dataclass
class GuideState:
    project: Path
    run: Runner
    env: Mapping[str, str]
    target: Target | None = None
    project_map: ProjectMap | None = None
    known: set[str] = field(default_factory=set)
    # True after a setup check with seven OK rows. `target` is the target of
    # the last check, also when that check failed.
    ready: bool = False
    # False with `dbtw web --no-remember`: the progress record is not read.
    remember: bool = True
    # The SQL dialect of `dbtw web --dialect`. None reads the SQL as generic SQL.
    dialect: str | None = None
    # A test hook: jobs looked up after JOBS. Production code never sets it.
    extra_jobs: tuple[Job, ...] = ()
    # The commit message and summary of each writing job, by job key.
    turn_text: dict[str, TurnText] = field(default_factory=dict)
    # Read from origin when a your-turn page first needs it.
    default_branch: DefaultBranch = field(default_factory=DefaultBranch)
    # The build lock of this server and the last build result of each job.
    builds: Builds = field(default_factory=Builds)
    # The work of the add job. Made on the first add page; None before.
    add: AddWork | None = None


@dataclass(frozen=True, slots=True)
class Row:
    """One row of the setup table. `message` is copy text with its values marked."""

    row: int
    status: str
    message: Markup | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Step:
    """One step of the rail. `state`: current, done, todo or locked (`_rail`)."""

    title: str
    url: str
    state: str


@dataclass(frozen=True, slots=True)
class Counter:
    """The place of a page (spec 16.1.8): one system, the steps of the rail.

    `step` is the number that the rail shows next to the step of the page,
    and `steps` the number of rail steps. On a step of several pages (a page
    that repeats), `part` is the unit of that step: rule, page (the sql and
    card pages, `_STEPS`) or file. `number` is the place of the page among
    the pages of the step. A total is None while an answer can still change it.
    """

    step: int
    steps: int | None
    part: str | None = None
    number: int = 0
    total: int | None = None


@dataclass(frozen=True, slots=True)
class Git:
    """What git shows at this page load. `error` is the text of a git that failed.

    `in_head` is True when each path that the caller gave (`_read_git`) is in
    the commit at HEAD. `team` is the team's project as git shows it (`Team`),
    from `origin/<default>`, else the local `<default>`. `team` is None when
    the tool cannot find the default branch. `push_folder` is True when the
    push URL of origin is a folder, not a git site (persona round 3: a push
    goes to the push URL, so the header reads that URL).
    """

    branch: BranchState | None = None
    remote: Remote | None = None
    in_head: bool = False
    error: Markup | None = None
    team: Team | None = None
    push_folder: bool = False


@dataclass(frozen=True, slots=True)
class Team:
    """The default branch of the team, its files, and the commits of HEAD that it lacks.

    `yours`: the files of the commit at HEAD that the default branch does not
    have. A file that git does not track yet is not in it (`BranchState`).
    """

    default: str
    files: frozenset[str]
    ahead: int
    yours: frozenset[str]


def guide_blueprint() -> Blueprint:
    guide = Blueprint("guide", __name__, url_prefix="/guide")
    guide.add_app_template_global(_say, "say")
    # Plain copy text, for a place that cannot hold markup: the <title>.
    guide.add_app_template_global(copy.text, "copy_text")
    guide.add_app_template_global(lambda key: key in copy.COPY, "has_copy")
    guide.add_app_template_filter(code_spans, "code")

    @guide.get("/")
    def home() -> str | Response:
        state = _state()
        if not state.ready:
            return redirect(url_for("guide.setup"))
        stale = _refresh(state)
        if stale is not None:
            return stale
        return render_template("guide/home.html", jobs=JOBS, **_frame(state, None, ()))

    @guide.route("/setup", methods=["GET", "POST"])
    def setup() -> str:
        state = _state()
        chosen = request.form.get("target") if request.method == "POST" else None
        return _setup_page(state, chosen or (state.target.name if state.target else None))

    @guide.post("/setup/state")
    def setup_state() -> str | Response:
        state = _state()
        folder = request.form.get("state_dir", "").strip()
        current = state.target.name if state.target else None
        if not folder:
            return _setup_page(state, current, _say("page.state.empty"))
        try:
            save_state_dir(state.project, Path(folder), state.run)
        except (
            NotAGitRepositoryError,
            StateFolderError,
            StateIsTargetError,
            StateWriteError,
            TargetPathError,
            GitError,
        ) as exc:
            return _setup_page(state, current, _say(exc.key, None, **exc.values))
        return redirect(url_for("guide.setup"))

    @guide.get("/<job_key>/<page_key>")
    def page(job_key: str, page_key: str) -> str | Response:
        here = _here(job_key, page_key)
        return here if isinstance(here, Response) else _render(here)

    @guide.post("/<job_key>/build")
    def build(job_key: str) -> str | Response:
        here = _here(job_key, "build")
        if isinstance(here, Response):
            return here
        if here.page.template != "run/build.html":
            abort(404)
        state = here.state
        assert state.project_map is not None and state.target is not None
        problem = build_now(
            state.builds,
            here.job,
            request.form.get("run"),
            state.project,
            state.target,
            state.project_map,
            state.run,
        )
        if problem is None:
            return redirect(_url(here.job, here.page), 303)
        return _render(here, built=problem)

    @guide.post("/<job_key>/<page_key>")
    def act(job_key: str, page_key: str) -> str | Response:
        """The one action of an add page. Other jobs have no POST but "Build now"."""
        if job_key != "add":
            abort(404)
        here = _here(job_key, page_key)
        if isinstance(here, Response):
            return here
        if not guide_add.has_post(here.page):
            abort(404)
        work = here.state.add
        assert work is not None
        at = here.shown.index((here.page, here.n))
        problem = guide_add.post(here.page, here.n, here.state, request.form)
        if problem is not None:
            return _render(here, refused=problem)
        # The action can change the work, and so the pages: go to the
        # instance that now follows this place in the list. A card answer can
        # add or remove pages before its card: go to the first page that the
        # person did not see (`guide_cards.after_answer`).
        guide_add.settle(work)
        after = _instances(here.state, here.job)
        place = at + 1
        if here.page.repeat == "card":
            place = guide_cards.after_answer(work, after)
        if place < len(after):
            page, n = after[place]
            return redirect(_url(here.job, page, n), 303)
        return redirect(url_for("guide.home"), 303)

    return guide


@dataclass(frozen=True, slots=True)
class _Here:
    """One instance of one page of a job, checked and ready to render.

    `shown` is the instances of the job, in order; `(page, n)` is one of them.
    """

    state: GuideState
    job: Job
    page: Page
    n: int
    shown: list[tuple[Page, int]]


def _here(job_key: str, page_key: str) -> _Here | Response:
    """The instance that the URL names, or the response that refuses it.

    404 for a job or page that is not declared, and for an `n` that names no
    instance of the page. The setup check when the guide is not ready. The
    paste page for an add page other than paste when there is no SQL yet.
    The page that `guide_add.gate` names for an add page that is not open yet:
    the first card with no answer, the first file not written, or the build page.
    """
    state = _state()
    declared = next((j for j in (*JOBS, *state.extra_jobs) if j.key == job_key), None)
    if declared is None or not declared.available:
        abort(404)
    page = next((p for p in declared.pages if p.key == page_key), None)
    if page is None:
        abort(404)
    if not state.ready:
        return redirect(url_for("guide.setup"))
    stale = _refresh(state)
    if stale is not None:
        return stale
    n = _index(request.args.get("n", "0"))
    if declared.key == "add":
        if state.add is None:
            # One folder for the life of the work: a question key names its path.
            state.add = guide_add.new_work()
        guide_add.settle(state.add)
        if page.key != "paste" and state.add.session is None:
            return _to_paste()
        if page.key not in ("paste", "area_pick") and not state.add.subject:
            # The branch name and the folder come from the area page.
            return redirect(url_for("guide.page", job_key="add", page_key="area_pick"), 303)
    job = _job(state, declared, page)
    shown = _instances(state, job)
    if (page, n) not in shown:
        abort(404)
    if declared.key == "add":
        assert state.add is not None
        # The add pages open only in order (`guide_add.gate`).
        gate = guide_add.gate(state.add, shown, shown.index((page, n)), state)
        if gate is not None:
            return redirect(_url(job, *shown[gate]), 303)
    return _Here(state, job, page, n, shown)


# The one form of `n`: ASCII digits, no leading zero, at most 6 of them. Any
# other form names no instance (404): `int()` would read "01", "١" or "１" as
# a second URL for one page, and fail with a server error on "²" or on a
# number too long to read.
_INDEX = re.compile(r"0|[1-9][0-9]{0,5}")


def _index(raw: str) -> int:
    """The instance number in the URL, or -1 (no instance) for any other form."""
    return int(raw) if _INDEX.fullmatch(raw) else -1


def _to_paste() -> Response:
    return redirect(url_for("guide.page", job_key="add", page_key="paste"), 303)


def _job(state: GuideState, declared: Job, page: Page) -> Job:
    """The job to serve on `page`.

    A build page of the add job needs the job of the work, for its build
    selection (`guide_add.add_job`). Every other page needs
    only the key and the declaration, and its instances come from
    `_instances`, so it does not pay for a second conversion of the work.
    """
    if declared.key == "add" and page.template.startswith("run/"):
        return guide_add.add_job(state.add)
    return declared


def _instances(state: GuideState, job: Job) -> list[tuple[Page, int]]:
    """The pages that the person sees, in order, each with its `n`.

    The add job takes them from its work. In another job a page that repeats
    for each tour rule shows once for each rule (not at all when the project
    has none), and every other page shows once.
    """
    if job.key == "add":
        return guide_add.instances(state.add)
    assert state.project_map is not None
    rules = tour_rules(state.project_map)
    shown: list[tuple[Page, int]] = []
    for page in job.pages:
        count = len(rules) if page.repeat == "rule" else 1
        shown.extend((page, n) for n in range(count))
    return shown


def _render(here: _Here, *, built: Problem | None = None, refused: Markup | None = None) -> str:
    """Render one instance.

    `built`: why the last "Build now" of a build page failed. `refused`: the
    copy text of an add page's action that the tool refused (`problem` in the
    template).
    """
    state, job, page, n = here.state, here.job, here.page, here.n
    assert state.project_map is not None and state.target is not None
    rule = tour_rules(state.project_map)[n] if page.repeat == "rule" else None
    taught = rule.teaches if rule is not None else page.teaches
    if job.key == "add":
        taught = guide_add.teaches(state.add, page, n)
    teaching = None
    if taught is not None:
        mode = "reminder" if taught in _known(state) else "full"
        teaching = (mode, _TERMS[taught])
    paths = _written(state, job)
    git = _read_git(state, paths)
    progress = _progress(git, paths)
    data: dict[str, object]
    highlight: list[str] = []
    if job.key == "add" and guide_add.has_data(page):
        # The add job's own data, also for a shared page (the branch page).
        assert state.add is not None
        data = {**guide_add.page_data(page, n, state), "problem": refused}
    elif page.template.startswith("turn/"):
        if job.key == "add":
            # Made at each load from the work and its latest build.
            assert state.add is not None
            _keep_turn_text(state, "add", guide_add.add_turn_text(state.add, state))
        text = state.turn_text.get(job.key)
        data = turn_data(page.key, state.project, state.run, text, state.default_branch)
        if page.key == "dashboards":
            data["places"] = production_places(state.project, guide_add.end_tables(state.add))
            data["build_url"] = _build_url(job, here.shown)
            data.update(change_commands(paths, text))
        if page.key == "review" and job.key == "add":
            assert state.add is not None
            data.update(guide_add.review_data(state.add))
        data.update(_turn_checks(state, git, progress))
        # Why the tool refused the action of the page (the review page).
        data["refused"] = refused
    elif page.template.startswith("run/"):
        parsed_at = state.project_map.parsed_at
        data = build_data(page.key, state.builds, job, state.target, parsed_at, built)
        data["join_step"] = None
        if job.key == "add" and guide_add.has_join_notes(state.add):
            # The line above the rows names the step of the join notes (Y1).
            data["join_step"] = _sql_step(here.shown)
    elif page.template.startswith("add/"):
        data = {"problem": refused}
    else:
        data, highlight = tour_data(page.key, _team_map(state.project_map, git.team), rule)
    if job.key == "add":
        # The stale answers that `settle` dropped: each add page names them once.
        assert state.add is not None
        data["dropped"] = guide_add.take_dropped(state.add)
    shown = here.shown
    urls = [_url(job, p, i) for p, i in shown]
    at = shown.index((page, n))
    onward = at + 1
    if job.key == "add" and page.key == "sql":
        # Next on a sql page skips the pages that the person saw.
        assert state.add is not None
        onward = guide_cards.onward(state.add, shown, at)
    steps_known = pages_known = True
    if job.key == "add":
        # No total while an answer can still add a step or a page.
        assert state.add is not None
        steps_known = guide_cards.steps_settled(state.add)
        pages_known = guide_cards.settled(state.add, shown)
    html = render_template(
        f"guide/{page.template}",
        page=page,
        teaching=teaching,
        uses={name: _TERMS[name] for name in page.uses},
        counter=_counter(shown, at, steps_known=steps_known, pages_known=pages_known),
        rule=rule,
        back=urls[at - 1] if at > 0 else None,
        next=urls[onward] if onward < len(urls) else url_for("guide.home"),
        **data,
        **_frame_of(
            state, git, job, _rail(job, shown, at, progress, _opens(state, job, shown)), highlight
        ),
    )
    if taught is not None:
        state.known.add(taught)
    return html


def _turn_checks(state: GuideState, git: Git, progress: TurnProgress) -> dict[str, object]:
    """What a your-turn page shows around its commands, from git at this load.

    `cd`: the command that goes to the folder of the project (an absolute
    path). `after_commit` and `after_push`: the header pill that git gives
    after the person runs the page's command, in plain text. `pushed_note`:
    the note under Your work after the push. The two after the push follow
    the push URL of origin (`Git.push_folder`).
    """
    on_origin, pushed = _pushed_keys(git)
    data: dict[str, object] = {
        "progress": progress,
        "cd": "cd " + shlex.quote(str(state.project.resolve())),
        "after_commit": None,
        "after_push": None,
        "pushed_note": copy.text(pushed),
        "uncommitted": bool(git.branch and git.branch.changes),
    }
    if git.branch is not None and git.remote is not None:
        name = git.branch.branch
        data["after_commit"] = copy.text("frame.branch.saved", branch=name)
        if git.team is not None:
            data["after_push"] = copy.text(on_origin, branch=name, default=git.team.default)
    return data


def _pushed_keys(git: Git) -> tuple[str, str]:
    """The pill key and the Your work note key of a pushed branch.

    "On the git site" only when the push URL of origin is a git site. A push
    to a folder is in that folder.
    """
    if git.push_folder:
        return "frame.branch.pushed.folder", "frame.work.pushed.folder"
    return "frame.branch.pushed", "frame.work.pushed"


def _keep_turn_text(state: GuideState, job_key: str, text: TurnText | None) -> None:
    if text is None:
        state.turn_text.pop(job_key, None)
    else:
        state.turn_text[job_key] = text


def _state() -> GuideState:
    state = current_app.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    return state


def _known(state: GuideState) -> set[str]:
    known = set(state.known)
    if state.remember:
        shown = load_progress(state.project).shown
        known |= {name for name, times in shown.items() if times >= FULL_SHOWINGS}
    return known


def _refresh(state: GuideState) -> Response | None:
    """Parse again when a project file is newer than the map.

    The check is setup row 5 (`parse_project`), then the production check of
    row 4 (`production_refusal`): a new parse can put the target where
    production writes. When either fails, the guide goes back to the setup
    check, which shows why.
    """
    if state.project_map is not None and not is_stale(state.project_map):
        return None
    dbt = find_dbt(state.project)
    assert state.target is not None
    parsed = parse_project(state.project, dbt, state.target, state.run) if dbt else None
    if (
        isinstance(parsed, ProjectMap)
        and production_refusal(state.project, state.target.name, parsed) is None
    ):
        state.project_map = parsed
        return None
    state.ready = False
    return redirect(url_for("guide.setup"))


# ---------------------------------------------------------------- setup


def _setup_page(state: GuideState, target: str | None, state_error: Markup | None = None) -> str:
    report = run_setup(state.project, target, state.run, state.env)
    state.target = report.target
    state.ready = report.ready
    if report.ready:
        state.project_map = load_map(state.project, project_manifest(state.project))
    rows = [
        Row(r.row, "ok" if r.ok else "fail", _say(r.key, None, **r.values), r.detail)
        for r in report.results
    ]
    rows += [Row(n, "skipped") for n in range(len(rows) + 1, 8)]
    show_state = any(r.key == "setup.fail.no_state" for r in report.results)
    return render_template(
        "guide/setup.html",
        rows=rows,
        ready=report.ready,
        targets=_targets(state),
        target=report.target,
        show_state=show_state or state_error is not None,
        state_error=state_error,
        **_frame(state, None, ()),
    )


def _targets(state: GuideState) -> tuple[Target, ...]:
    """The targets to offer. Row 3 of the check says why when there are none."""
    if not (state.project / "dbt_project.yml").is_file():
        return ()
    try:
        return list_targets(state.project, state.env)
    except (ProfilesNotFoundError, ProjectProfileMissingError, SettingsFileError):
        return ()


# ---------------------------------------------------------------- frame


def _frame(
    state: GuideState, job: Job | None, steps: Sequence[Step], highlight: Sequence[str] = ()
) -> dict[str, object]:
    """What the header and the left rail show, from git read at this page load."""
    return _frame_of(state, _read_git(state), job, steps, highlight)


def _read_git(state: GuideState, paths: Sequence[str] = ()) -> Git:
    """Git at this page load. `paths`: the files whose commit the page needs to know."""
    try:
        branch = branch_state(state.project, state.run)
        remote = remote_state(state.project, branch.branch, state.run)
        # Before the first commit no file is in a commit.
        found = remote.head is not None and in_head(state.project, paths, state.run)
        team = _read_team(state, remote)
        origin = origin_urls(state.project, state.run)
    except GitError as exc:
        return Git(error=_say(exc.key, None, **exc.values))
    folder = origin is not None and remote_is_folder(origin.push)
    return Git(branch, remote, found, team=team, push_folder=folder)


def _read_team(state: GuideState, remote: Remote) -> Team | None:
    """The team's project as git shows it, without the network (`Git.team`).

    The name of the default branch is the one that a your-turn page read, else
    `origin/HEAD`. Git knows the team's project only after a fetch: the tool
    does not fetch, so a branch that the team accepted shows as accepted after
    the next fetch or pull of the person.
    """
    if state.default_branch.name is None:
        # Kept like a read of a your-turn page: git reads the name once.
        state.default_branch.name = local_default_branch(state.project, state.run)
    default = state.default_branch.name
    if default is None or remote.head is None:
        return None
    ref = team_ref(state.project, default, state.run)
    if ref is None:
        return None
    files = files_at(state.project, ref, state.run)
    yours = files_at(state.project, "HEAD", state.run) - files
    return Team(default, files, commits_ahead(state.project, ref, state.run), yours)


def _frame_of(
    state: GuideState, git: Git, job: Job | None, steps: Sequence[Step], highlight: Sequence[str]
) -> dict[str, object]:
    """The header pill and the note under Your work say only what git shows.

    The pill is one of four states, in plain words (persona round 2, R8):
    files not saved in git; saved, not on the git site; on the git site and
    not in the default branch yet; no change from the default branch. The
    pill shows on every page, so it names no term that a late page teaches.
    Without a default branch (`Git.team` is None) the last two states are
    one: "no changes".

    "Saved, not on the git site": HEAD has commits that no remote branch
    has, or commits that the default branch lacks while the branch of the
    same name on origin is not at HEAD. "On the git site" rests on that
    branch at HEAD (`Remote.pushed`), and says "git site" only when the push
    URL of origin is one (`_pushed_keys`). The tool cannot see a pull
    request, so that pill claims none, and no wait for the team (persona
    round 4, U3). It is a normal state, not a warning: its pill has its own
    class, `wait` (persona round 3, T4).

    The note under Your work: not committed, committed, or pushed. The
    pushed note shows only with the pushed pill: a branch with commits that
    the default branch lacks, at HEAD on origin. The default branch at
    origin, or a branch that the default branch has, has no such commit, so
    it gets no note (persona round 4, U1). With no file to save, the line
    above the note says whether the branch has committed files that the
    default branch lacks (`frame.work.none.saved`, persona round 3, T2):
    they are in the group "Only on your branch", right under it.

    `said_open`: the person said on the review page that the pull request is
    open (`AddWork.pr_open`), and the current branch is the branch of that
    work. The note says only that (persona round 6, X2).
    """
    branch, remote = git.branch, git.remote
    note: str | None = None
    on_origin, pushed = _pushed_keys(git)
    ahead = git.team is not None and git.team.ahead > 0
    if branch is None or remote is None:
        assert git.error is not None
        pill = ("error", git.error)
    elif branch.changes:
        count = len(branch.changes)
        key = copy.count_key("frame.branch.work", count)
        pill = ("work", _say(key, branch=branch.branch, count=str(count)))
        note = "frame.work.note"
    elif remote.unpushed or (ahead and not remote.pushed):
        pill = ("work", _say("frame.branch.saved", branch=branch.branch))
        note = "frame.work.committed"
    elif git.team is not None and ahead:
        pill = ("wait", _say(on_origin, branch=branch.branch, default=git.team.default))
        note = pushed
    elif git.team is not None and branch.branch != git.team.default:
        said = _say("frame.branch.same", branch=branch.branch, default=git.team.default)
        pill = ("clean", said)
    else:
        pill = ("clean", _say("frame.branch.clean", branch=branch.branch))
    project_map = state.project_map
    tree, yours = _tree(project_map, branch.changes if branch else (), highlight, git.team)
    tree, tree_hidden = _folded(tree)
    # Persona round 6, X2: only what the person said on the review page, and
    # only on the branch of that work.
    work = state.add
    said_open = (
        work is not None
        and work.pr_open
        and work.branch is not None
        and branch is not None
        and branch.branch == work.branch.name
    )
    return {
        "project_name": project_map.project_name if project_map else state.project.name,
        "pill": pill,
        "branch": branch,
        "work_note": note,
        "said_open": said_open,
        "work_none": "frame.work.none.saved" if yours else "frame.work.none",
        "job": job,
        "steps": steps,
        "tree": tree,
        "tree_yours": yours,
        "tree_hidden": tree_hidden,
        "team_default": git.team.default if git.team else None,
        "team_known": git.team is not None,
    }


def _team_map(project_map: ProjectMap, team: Team | None) -> ProjectMap:
    """`project_map` with only the models, seeds and snapshots in the default branch.

    The tour shows the team's project, as the side bar does ("The files in
    main"). A model that the person wrote and did not merge is not in it
    (issue #102). Without a default branch (`team` is None), the whole map.
    """
    if team is None:
        return project_map
    dropped = {
        uid
        for uid, node in project_map.nodes.items()
        if node.kind in ("model", "seed", "snapshot")
        and node.path is not None
        and node.path not in team.files
    }
    if not dropped:
        return project_map
    nodes = {
        uid: dataclasses.replace(
            node,
            parents=tuple(p for p in node.parents if p not in dropped),
            children=tuple(c for c in node.children if c not in dropped),
        )
        for uid, node in project_map.nodes.items()
        if uid not in dropped
    }
    folders = tuple(
        dataclasses.replace(folder, models=tuple(u for u in folder.models if u not in dropped))
        for folder in project_map.folders
        if not folder.models or any(u not in dropped for u in folder.models)
    )
    return dataclasses.replace(project_map, nodes=nodes, folders=folders)


def _written(state: GuideState, job: Job) -> tuple[str, ...]:
    """The files that `job` wrote. Only the add job writes in this version."""
    return guide_add.turn_paths(state.add) if job.key == "add" else ()


def _progress(git: Git, paths: Sequence[str]) -> TurnProgress:
    """What git shows of the commit and the push of `paths` (read by `_read_git`)."""
    return turn_progress(git.branch, git.remote, git.in_head, paths)


TreeLine = tuple[str, str, bool, ChangeKind | None]


def _tree(
    project_map: ProjectMap | None,
    changes: Sequence[Change],
    highlight: Sequence[str],
    team: Team | None,
) -> tuple[list[TreeLine], list[tuple[str, ChangeKind | None]]]:
    """The team's project, and the files that are only on the branch of the person.

    The first list: lines of (kind, name, highlighted, change) for the folders
    of the project map and their files. With a default branch (`team`), a
    file is in it only when git shows it in that branch (persona round 2, R2:
    a local commit is not the team's project), and a folder only when one of
    its files is. The second list: (path, change) for each file of the commit
    at HEAD that the default branch lacks (`Team.yours`), in path order, with
    its change when git shows one after the commit. A file that git does not
    track, or has not committed, is on no branch: it is only in Your work
    (persona round 4, U8). Without a default branch every file of the map is
    in the first list, and the second list is empty.

    Each folder also lists its .yml files, after its models and seeds
    (persona round 6, X5: a page names the team file that declares a
    source, and the tree must show it). The project map holds no node for a
    .yml file, so with a default branch they come from the files of git in
    that branch (`Team.files`), else from the folder on disk (`_yml_files`).

    A removed file is not in the tree: it is no longer on disk.
    """
    kinds: dict[str, ChangeKind] = {
        change.path: change.kind for change in changes if change.kind != "deleted"
    }
    yours: list[tuple[str, ChangeKind | None]] = []
    if team is not None:
        yours = [(path, kinds.get(path)) for path in sorted(team.yours)]
    if project_map is None:
        return [], yours
    lines: list[TreeLine] = []
    for folder in project_map.folders:
        files: list[TreeLine] = []
        for uid in folder.models:
            path = project_map.nodes[uid].path or ""
            if team is not None and path not in team.files:
                continue
            files.append(("file", PurePosixPath(path).name, uid in highlight, kinds.get(path)))
        for path in _yml_files(project_map.root, folder.path, team):
            files.append(("file", PurePosixPath(path).name, False, kinds.get(path)))
        if files or team is None:
            lines.append(("folder", folder.path + "/", folder.path in highlight, None))
            lines.extend(files)
    return lines, yours


# A side bar with more folders than this shows only the folders that the
# page names or that hold a change (issue #76): spellbook has hundreds.
_TREE_FOLDERS = 30


def _folded(lines: list[TreeLine]) -> tuple[list[TreeLine], int]:
    """The lines of the tree to show, and how many folders are not in them.

    A tree of at most `_TREE_FOLDERS` folders is shown whole. A larger one
    keeps each folder that is highlighted, or that holds a highlighted or
    changed file, with all its files. The page then says how many folders
    it left out.
    """
    groups: list[list[TreeLine]] = []
    for line in lines:
        if line[0] == "folder" or not groups:
            groups.append([line])
        else:
            groups[-1].append(line)
    if len(groups) <= _TREE_FOLDERS:
        return lines, 0
    kept = [group for group in groups if any(line[2] or line[3] for line in group)]
    return [line for group in kept for line in group], len(groups) - len(kept)


_YML = (".yml", ".yaml")


def _yml_files(root: Path, folder: str, team: Team | None) -> list[str]:
    """The .yml files right in `folder`, as project paths, in path order.

    With a default branch (`team`), the files that git has there. Without
    one, the files on disk, as the rest of the tree is then.
    """
    if team is not None:
        return sorted(
            path
            for path in team.files
            if PurePosixPath(path).suffix in _YML
            and PurePosixPath(path).parent.as_posix() == folder
        )
    found = root / folder
    if not found.is_dir():
        return []
    return sorted(
        f"{folder}/{entry.name}"
        for entry in found.iterdir()
        if entry.is_file() and entry.suffix in _YML
    )


def _url(job: Job, page: Page, n: int = 0) -> str:
    url = url_for("guide.page", job_key=job.key, page_key=page.key)
    return f"{url}?n={n}" if page.repeat is not None else url


# The pages of one step that is cut into pages of several kinds (spec
# 16.1.8), by `Page.repeat`: the step, its rail title, and the part that the
# counter names. The sql pages and the cards are one step (15.2.2, 15.2.3):
# an answer can make a model, and its sql page then comes after cards that
# the person saw. In one step, the counter counts its pages in the order of
# the walk and never goes back. All the files are one step (15.2.4, 16.3.1).
_STEPS = {
    "model": ("repeat:sql_card", "page.sql_card.step", "page"),
    "card": ("repeat:sql_card", "page.sql_card.step", "page"),
    "file": ("repeat:file", "page.file.step", "file"),
}

# The your-turn steps that only git can show done: the person runs them.
_GIT_STEPS = ("commit", "push", "review")


def _step(page: Page) -> str:
    grouped = _STEPS.get(page.repeat or "")
    return grouped[0] if grouped is not None else page.key


def _counter(
    shown: Sequence[tuple[Page, int]], at: int, *, steps_known: bool, pages_known: bool
) -> Counter:
    """The counter of instance `at`, in the steps of the rail (`_rail`, `_step`).

    The rail numbers its steps in the order of their first instance, so the
    step number here is the number that the rail shows. A page that repeats
    also shows its place among the instances of its step, in the order of
    `shown`, with the part that `_STEPS` names for its step. `steps_known`
    and `pages_known`: the two totals are final.
    """
    order = list(dict.fromkeys(_step(page) for page, _n in shown))
    page = shown[at][0]
    step = _step(page)
    number = order.index(step) + 1
    steps = len(order) if steps_known else None
    if page.repeat is None:
        return Counter(number, steps)
    same = [index for index, (other, _n) in enumerate(shown) if _step(other) == step]
    total = len(same) if pages_known else None
    grouped = _STEPS.get(page.repeat or "")
    part = grouped[2] if grouped is not None else page.repeat
    return Counter(number, steps, part, same.index(at) + 1, total)


def _build_url(job: Job, shown: Sequence[tuple[Page, int]]) -> str | None:
    """The URL of the build page of `shown`, or None when the job has no build page.

    W16 (spec 18.12.3): the build page builds a file that the person changed,
    so step 2 of a change on the dashboards page links to it.
    """
    for page, n in shown:
        if page.template == "run/build.html":
            return _url(job, page, n)
    return None


def _sql_step(shown: Sequence[tuple[Page, int]]) -> str:
    """The rail number of the sql pages of the add job: the step of the join notes."""
    at = next(at for at, (page, _n) in enumerate(shown) if page.key == "sql")
    return str(_counter(shown, at, steps_known=False, pages_known=False).step)


def _opens(
    state: GuideState, job: Job, shown: Sequence[tuple[Page, int]]
) -> Callable[[int], bool] | None:
    """Which later instances the rail links to, or None for no later link.

    After the person said on the review page that the pull request is open,
    the person walked each page of the add job once. A change by hand then
    sends each your-turn page to the build page until a new build passes.
    Page 41 says to come back to it from the rail (persona round 7, Y3), so
    the rail links to each later page that the guide opens (`guide_add.gate`).
    """
    work = state.add
    if job.key != "add" or work is None or not work.pr_open:
        return None
    return lambda index: guide_add.gate(work, shown, index, state) is None


def _rail(
    job: Job,
    shown: Sequence[tuple[Page, int]],
    at: int,
    progress: TurnProgress,
    opens: Callable[[int], bool] | None = None,
) -> tuple[Step, ...]:
    """One step for each distinct page (spec 16.1.8), linked to its first instance.

    The sql pages and the card pages are one step, and the file pages are one
    step (`_STEPS`): an answer can add a card of a new kind before the cards
    that the person saw, and the order of the steps must not change. A step is done when its
    first instance comes before the current instance, except the your-turn
    steps that the person does in git. Commit is done only when git shows the
    commit, push only when git shows the push, and review only after a push
    that git shows. Before that, a step before the current one is "todo": a
    click on Next is not a commit.

    A step after the current one is locked, except when `opens` (`_opens`)
    says that the guide opens its first instance. Then it is done, or for a
    git step, done or "todo" as git shows it.
    """
    current = _step(shown[at][0])
    first: dict[str, tuple[int, Page, int]] = {}
    for index, (page, n) in enumerate(shown):
        first.setdefault(_step(page), (index, page, n))
    by_git = {"commit": progress.committed, "push": progress.pushed, "review": progress.pushed}
    steps: list[Step] = []
    for step, (index, page, n) in first.items():
        git_step = page.template.startswith("turn/") and page.key in _GIT_STEPS
        if step == current:
            state = "current"
        elif git_step and by_git[page.key] and (page.key != "review" or index < at):
            state = "done"
        elif index < at:
            state = "todo" if git_step else "done"
        elif opens is not None and opens(index):
            state = ("done" if by_git[page.key] else "todo") if git_step else "done"
        else:
            state = "locked"
        grouped = _STEPS.get(page.repeat or "")
        title = grouped[1] if grouped is not None else page.title
        steps.append(Step(title, _url(job, page, n), state))
    return tuple(steps)
