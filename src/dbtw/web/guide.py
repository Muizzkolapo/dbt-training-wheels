"""The guide at `/guide/`: the setup check, the home screen and the tour.

The guide lives beside the old walk and shares nothing with it but the Flask
app. `GuideState` is the one mutable guide object, kept as
`app.config["dbtw_guide"]`.

Every sentence on a guide page comes from `dbtw.core.copy` (in an element
with `data-copy`), from the glossary (`data-term`), or is project data
(`data-project`). The templates write no sentence of their own.

Known terms: a term is known when this server session showed it, or when the
progress record says the person saw it `FULL_SHOWINGS` times and `--no-remember`
is off. The guide reads the progress record. It does not write it in S1.
"""

from __future__ import annotations

import string
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from markupsafe import Markup, escape
from werkzeug.wrappers.response import Response

from dbtw.core import copy
from dbtw.core.dbtrun import Runner, find_dbt
from dbtw.core.gitops import BranchState, Change, ChangeKind, GitError, branch_state
from dbtw.core.guide import JOBS, Job, Page
from dbtw.core.profiles import (
    ProfilesNotFoundError,
    ProjectProfileMissingError,
    Target,
    list_targets,
)
from dbtw.core.progress import FULL_SHOWINGS, load_progress
from dbtw.core.projectmap import Node, ProjectMap, chain_to_exposure, is_stale, load_map
from dbtw.core.rules import Rule, common_materialization, detect_rules
from dbtw.core.setup import (
    NotAGitRepositoryError,
    StateFolderError,
    StateWriteError,
    parse_project,
    run_setup,
    save_state_dir,
)
from dbtw.core.teach import GUIDE_TERMS, Term
from dbtw.web.guide_turn import DefaultBranch, TurnText, turn_data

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
    # A test hook: jobs looked up after JOBS. Production code never sets it.
    extra_jobs: tuple[Job, ...] = ()
    # The commit message and summary of each writing job, by job key.
    turn_text: dict[str, TurnText] = field(default_factory=dict)
    # Read from origin when a your-turn page first needs it.
    default_branch: DefaultBranch = field(default_factory=DefaultBranch)


@dataclass(frozen=True, slots=True)
class Row:
    """One row of the setup table. `message` is copy text with its values marked."""

    row: int
    status: str
    message: Markup | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Step:
    title: str
    url: str
    state: str


def guide_blueprint() -> Blueprint:
    guide = Blueprint("guide", __name__, url_prefix="/guide")
    guide.add_app_template_global(_say, "say")
    # Plain copy text, for a place that cannot hold markup: the <title>.
    guide.add_app_template_global(copy.text, "copy_text")
    guide.add_app_template_global(lambda key: key in copy.COPY, "has_copy")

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
        except (NotAGitRepositoryError, StateFolderError, StateWriteError, GitError) as exc:
            return _setup_page(state, current, _say(exc.key, None, **exc.values))
        return redirect(url_for("guide.setup"))

    @guide.get("/<job_key>/<page_key>")
    def page(job_key: str, page_key: str) -> str | Response:
        state = _state()
        jobs = (*JOBS, *state.extra_jobs)
        job = next((j for j in jobs if j.key == job_key and j.available), None)
        page = next((p for p in job.pages if p.key == page_key), None) if job else None
        if job is None or page is None:
            abort(404)
        if not state.ready:
            return redirect(url_for("guide.setup"))
        stale = _refresh(state)
        if stale is not None:
            return stale
        assert state.project_map is not None
        rules = detect_rules(state.project_map)
        pages = tuple(p for p in job.pages if p.key != "rule" or rules)
        if page not in pages:
            abort(404)
        rule, n = None, 0
        if page.key == "rule":
            n = _index(request.args.get("n", "0"), len(rules))
            rule = rules[n]
        taught = rule.teaches if rule is not None else page.teaches
        teaching = None
        if taught is not None:
            mode = "reminder" if taught in _known(state) else "full"
            teaching = (mode, _TERMS[taught])
        if page.template.startswith("turn/"):
            text = state.turn_text.get(job.key)
            turn = turn_data(page.key, state.project, state.run, text, state.default_branch)
            data, highlight = turn, []
        else:
            data, highlight = _page_data(page.key, state.project_map, rule)
        urls = _urls(job, pages, len(rules))
        here = urls.index(_url(job, page, n))
        html = render_template(
            f"guide/{page.template}",
            page=page,
            teaching=teaching,
            uses={name: _TERMS[name] for name in page.uses},
            position=(pages.index(page) + 1, len(pages)),
            rule=rule,
            rule_position=(n + 1, len(rules)),
            back=urls[here - 1] if here > 0 else None,
            next=urls[here + 1] if here + 1 < len(urls) else url_for("guide.home"),
            **data,
            **_frame(state, job, _rail(job, pages, page), highlight),
        )
        if taught is not None:
            state.known.add(taught)
        return html

    return guide


def _state() -> GuideState:
    state = current_app.config.get("dbtw_guide")
    if not isinstance(state, GuideState):
        # No project is known yet: the old entry screen asks for one.
        abort(redirect("/"))
    return state


def _index(raw: str, count: int) -> int:
    if not raw.isdigit() or int(raw) >= count:
        abort(404)
    return int(raw)


def _known(state: GuideState) -> set[str]:
    known = set(state.known)
    if state.remember:
        shown = load_progress(state.project).shown
        known |= {name for name, times in shown.items() if times >= FULL_SHOWINGS}
    return known


def _refresh(state: GuideState) -> Response | None:
    """Parse again when a project file is newer than the map.

    The check is setup row 5 (`parse_project`). When it fails, the guide goes
    back to the setup check, which shows why.
    """
    if state.project_map is not None and not is_stale(state.project_map):
        return None
    dbt = find_dbt(state.project)
    assert state.target is not None
    parsed = parse_project(state.project, dbt, state.target, state.run) if dbt else None
    if isinstance(parsed, ProjectMap):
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
        state.project_map = load_map(state.project, state.project / "target" / "manifest.json")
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
    except (ProfilesNotFoundError, ProjectProfileMissingError):
        return ()


# ---------------------------------------------------------------- frame


def _frame(
    state: GuideState, job: Job | None, steps: Sequence[Step], highlight: Sequence[str] = ()
) -> dict[str, object]:
    """What the header and the left rail show. Git is read at each page load."""
    branch: BranchState | None = None
    try:
        branch = branch_state(state.project, state.run)
    except GitError as exc:
        pill = ("error", _say(exc.key, None, **exc.values))
    else:
        if branch.changes:
            count = len(branch.changes)
            key = "frame.branch.work.one" if count == 1 else "frame.branch.work"
            pill = ("work", _say(key, branch=branch.branch, count=str(count)))
        else:
            pill = ("clean", _say("frame.branch.clean", branch=branch.branch))
    project_map = state.project_map
    return {
        "project_name": project_map.project_name if project_map else state.project.name,
        "pill": pill,
        "branch": branch,
        "job": job,
        "steps": steps,
        "tree": _tree(project_map, branch.changes if branch else (), highlight),
    }


def _tree(
    project_map: ProjectMap | None, changes: Sequence[Change], highlight: Sequence[str]
) -> list[tuple[str, str, bool, ChangeKind | None]]:
    """Lines of (kind, name, highlighted, change) for the folders and their files.

    A removed file is not in the tree: it is no longer on disk.
    """
    if project_map is None:
        return []
    kinds: dict[str, ChangeKind] = {
        change.path: change.kind for change in changes if change.kind != "deleted"
    }
    lines: list[tuple[str, str, bool, ChangeKind | None]] = []
    for folder in project_map.folders:
        lines.append(("folder", folder.path + "/", folder.path in highlight, None))
        for uid in folder.models:
            node = project_map.nodes[uid]
            path = node.path or ""
            name = PurePosixPath(path).name
            lines.append(("file", name, uid in highlight, kinds.get(path)))
    return lines


def _url(job: Job, page: Page, n: int = 0) -> str:
    url = url_for("guide.page", job_key=job.key, page_key=page.key)
    return f"{url}?n={n}" if page.key == "rule" else url


def _urls(job: Job, pages: Sequence[Page], rules: int) -> list[str]:
    urls: list[str] = []
    for page in pages:
        count = rules if page.key == "rule" else 1
        urls.extend(_url(job, page, n) for n in range(count))
    return urls


def _rail(job: Job, pages: Sequence[Page], current: Page) -> tuple[Step, ...]:
    at = pages.index(current)
    return tuple(
        Step(p.title, _url(job, p), "done" if i < at else "current" if i == at else "locked")
        for i, p in enumerate(pages)
    )


# ---------------------------------------------------------------- page data


def _in_folder(project_map: ProjectMap, name: str) -> list[Node]:
    """The models in each folder whose path has the part `name`."""
    return [
        node
        for folder in project_map.folders
        if name in PurePosixPath(folder.path).parts
        for uid in folder.models
        if (node := project_map.nodes[uid]).kind == "model"
    ]


def _page_data(
    key: str, project_map: ProjectMap, rule: Rule | None
) -> tuple[dict[str, object], list[str]]:
    """What the page `key` shows, and the tree lines (ids or folders) it is about."""
    nodes = project_map.nodes
    if key == "folders":
        return {"folders": project_map.folders}, []
    if key in ("staging", "mart"):
        models = _in_folder(project_map, "staging" if key == "staging" else "marts")
        return {"models": models}, [m.unique_id for m in models]
    if key == "materialized":
        folders = [
            f for f in project_map.folders if any(nodes[u].kind == "model" for u in f.models)
        ]
        return {"folders": folders}, [f.path for f in folders]
    if key == "data_moves":
        chain = chain_to_exposure(project_map)
        source = chain[0] if chain and chain[0].kind == "source" else None
        # A source id is source.<project>.<source name>.<table name>.
        parts = source.unique_id.split(".") if source else ["", "", "", ""]
        data = {
            "chain": chain,
            "first": chain[1] if source and len(chain) > 1 else None,
            "source_name": parts[2],
            "table_name": parts[3],
        }
        return data, [n.unique_id for n in chain]
    if key == "ref":
        readers = [
            n
            for n in sorted(nodes.values(), key=lambda n: n.name)
            if n.kind == "model" and any(nodes[p].kind == "model" for p in n.parents if p in nodes)
        ]
        on_chain = [n for n in chain_to_exposure(project_map) if n in readers]
        model = on_chain[-1] if on_chain else (readers[0] if readers else None)
        parents = [nodes[p] for p in model.parents if nodes[p].kind == "model"] if model else []
        shown = [model, *parents] if model else []
        return {"model": model, "parents": parents}, [n.unique_id for n in shown]
    assert rule is not None
    if rule.folder is None:
        return {"made_as": None}, []
    made_as, _followed, _models = common_materialization(project_map, rule.folder)
    return {"made_as": made_as}, [rule.folder]


def _say(key: str, uses: Mapping[str, Term] | None = None, **values: object) -> Markup:
    """The copy text `key` in a `data-copy` element.

    Each placeholder value is project data in a `data-project` element. In the
    fixed words, the first use of each earlier term gets its meaning on hover.
    """
    out = Markup("")
    for literal, name, _spec, _conversion in string.Formatter().parse(copy.COPY[key]):
        out += _underline(literal, uses or {})
        if name is not None:
            out += Markup('<span data-project="name">{}</span>').format(values[name])
    return Markup('<span data-copy="{}">{}</span>').format(key, out)


def _underline(text: str, uses: Mapping[str, Term]) -> Markup:
    """`text` with the first use of each term in `uses` marked."""
    lowered = text.lower()
    spans: list[tuple[int, int, Term]] = []
    for term in uses.values():
        found = [(lowered.find(s.lower()), s) for s in term.spellings]
        found = [(at, s) for at, s in found if at >= 0]
        if found:
            at, spelling = min(found)
            if all(at >= end or at + len(spelling) <= start for start, end, _ in spans):
                spans.append((at, at + len(spelling), term))
    out = Markup("")
    cursor = 0
    for start, end, term in sorted(spans, key=lambda s: s[0]):
        out += escape(text[cursor:start])
        out += Markup('<span class="t" data-term="{}" data-def="{}">{}</span>').format(
            term.name, term.plain.replace("`", ""), text[start:end]
        )
        cursor = end
    return out + escape(text[cursor:])
