"""The end of the add job: the build of the written files, and your turn.

Spec 16.2 "Add a new model" pages 8 and 10 to 14, 7.10.3, 7.10.5 and 14.3.
The build page builds the models and seeds whose files are written. The
your-turn pages show the commit message and the pull request summary of the
work (`guide_add.add_turn_text`), made at each page load from the work and
the last build.

The pages open only in order: the build pages after every file is written,
and the your-turn pages after a build that passed (7.10.3, "Next is disabled
until the build ran").

Each test drives the Flask app over a copy of the `guide_shop` project, with
git for real against a bare `origin`, as `test_guide_add_files` does. dbt
does not run: the fake runner answers the build with a results fixture.
"""

from __future__ import annotations

import json
import shlex

from tests.unit.web.test_guide_add_files import (
    BRANCH,
    CLEAN,
    SEED,
    _answer_the_rest,
    _clean,
    _start,
    _url,
)
from tests.unit.web.test_guide_add_start import (
    _out,
    _paste,
    _pick_if_offered,
    _post,
    _state,
    _texts,
    _work,
)
from tests.unit.web.test_guide_add_start import guide as guide  # noqa: F401  (fixture)
from tests.unit.web.test_guide_routes import El, Guide, _git, has, page_body, pill, squash

from dbtw.core import copy
from dbtw.core.exists import ExistingMeasure
from dbtw.web import guide_files
from dbtw.web.guide_add import add_turn_text

BUILD = "/guide/add/build"
UNKNOWN_KEY = {
    "assemble.clean_copy.weekly.shop.payments": "accept",
    "assemble.key.weekly": "key_unknown",
}


def _write_all(guide: Guide) -> list[str]:
    """Review and write every file of the work, in page order. Returns the paths."""
    files = guide_files.preview_files(_work(guide))
    for n, item in enumerate(files):
        url = _url(f"file_{item.kind}", n)
        guide.get(url)
        _post(guide, url, {})
    assert _work(guide).written == [item.path for item in files]
    return [item.path for item in files]


def _token(root: El) -> str:
    (field,) = page_body(root).all(lambda e: e.tag == "input" and e.attrs.get("name") == "run")
    return field.attrs["value"]


def _build(guide: Guide) -> None:
    """Open the build page and click Build now with the token of that page."""
    token = _token(guide.get(BUILD))
    assert _post(guide, BUILD, {"run": token}) == BUILD


def _builds(guide: Guide) -> list[tuple[str, ...]]:
    return [c for c in guide.runner.calls if c[0] != "git" and c[1] == "build"]


def _summary(guide: Guide) -> list[str]:
    root = guide.get("/guide/add/review")
    (pre,) = page_body(root).all(has("data-project", "summary"))
    return pre.text().splitlines()


def _commands(root: El) -> list[str]:
    return [e.text() for e in page_body(root).all(has("data-project", "command"))]


def _goes_to(guide: Guide, url: str) -> str:
    response = guide.client.get(url)
    assert response.status_code == 303, (url, response.status_code)
    return response.headers["Location"]


def _clean_lines(built: bool) -> list[str]:
    """The summary of the `_clean` work: two models, no seed, then the build line.

    The key of weekly is known. The key card of stg_shop__payments keeps its
    proposed answer, "I do not know", so its key line follows the build line.
    """
    check = (
        copy.text("add.summary.built", built="5", passed="8")
        if built
        else copy.text("add.summary.not_built")
    )
    return [
        copy.text("add.summary.model", model="stg_shop__payments", folder="models/staging/shop"),
        copy.text("add.summary.model", model="weekly", folder="models/marts/marketing"),
        check,
        copy.text("add.summary.key_unknown", model="stg_shop__payments"),
    ]


# ---------------------------------------------------------------- the summary


def test_summary_says_no_key_test_when_the_key_is_unknown(guide: Guide) -> None:
    _start(guide, CLEAN, UNKNOWN_KEY)
    paths = _write_all(guide)
    # No key test file: the key is not known.
    assert not [path for path in paths if path.startswith("tests/")]
    _build(guide)
    lines = _summary(guide)
    unknown = copy.text("add.summary.key_unknown", model="weekly")
    assert "No key test: the key is not known." in unknown
    # One key line for each model whose key is not known, in name order.
    assert lines == [*_clean_lines(built=True), unknown]


def test_summary_has_no_key_line_for_a_known_key(guide: Guide) -> None:
    _clean(guide)
    _write_all(guide)
    _build(guide)
    lines = _summary(guide)
    assert lines == _clean_lines(built=True)
    assert copy.text("add.summary.key_unknown", model="weekly") not in lines


def test_summary_names_the_close_model(guide: Guide) -> None:
    _clean(guide)
    # What the area page keeps when the team has a close model (`_post_area`),
    # and the action of the close page (`_post_close`).
    _work(guide).close = ExistingMeasure(
        "fct_totals", "models/marts/marketing/fct_totals.sql", "sum(amount)"
    )
    _work(guide).close_seen = True
    _write_all(guide)
    _build(guide)
    lines = _summary(guide)
    close = copy.text("add.summary.close", model="fct_totals", measure="sum(amount)")
    assert lines == [*_clean_lines(built=True), close]


def test_summary_without_a_build_that_passed_claims_no_build(guide: Guide) -> None:
    _clean(guide)
    state = _state(guide)
    work = _work(guide)
    assert add_turn_text(work, state) is None
    _write_all(guide)
    text = add_turn_text(work, state)
    assert text is not None
    assert list(text.summary) == _clean_lines(built=False)
    guide.runner.build = "failed"
    _build(guide)
    text = add_turn_text(work, state)
    assert text is not None
    assert list(text.summary) == _clean_lines(built=False)
    # The next build passes: the summary follows the latest build.
    guide.runner.build = "ok"
    _build(guide)
    text = add_turn_text(work, state)
    assert text is not None
    assert list(text.summary) == _clean_lines(built=True)


def test_summary_of_a_seed_names_the_seed(guide: Guide) -> None:
    seed_sql = (
        "WITH status_names(code, label) AS (VALUES (1, 'Placed'), (2, 'Shipped'))\n"
        "SELECT o.id, MAX(s.label) AS label FROM shop.orders AS o\n"
        "LEFT JOIN status_names AS s ON s.code = o.status GROUP BY o.id\n"
    )
    _start(
        guide,
        seed_sql,
        {"assemble.seed.weekly.status_names": "accept", "assemble.key.weekly": "key_yes:id"},
    )
    _write_all(guide)
    _build(guide)
    assert _summary(guide) == [
        copy.text("add.summary.model", model="stg_weekly", folder="models/staging/shop"),
        copy.text("add.summary.seed", seed="weekly_status_names", folder="seeds"),
        copy.text("add.summary.built", built="5", passed="8"),
    ]


# ---------------------------------------------------------------- the commit page


def test_commit_page_lists_each_written_path(guide: Guide) -> None:
    _clean(guide)
    paths = _write_all(guide)
    _build(guide)
    _cd, add, commit = _commands(guide.get("/guide/add/commit"))
    # git status order: each written file by its own path, never a folder.
    assert add == "git add -- " + " ".join(sorted(paths))
    named = add.removeprefix("git add -- ").split(" ")
    assert all((guide.project / path).is_file() for path in named)
    message = copy.text("add.commit_message", models="stg_shop__payments, weekly")
    assert commit == "git commit -m " + shlex.quote(message)
    # The tool commits nothing.
    assert _out(guide.project, "log", "--oneline", "main..HEAD") == ""


# ---------------------------------------------------------------- the build page


def test_build_page_selects_the_written_models(guide: Guide) -> None:
    _clean(guide)
    _write_all(guide)
    _build(guide)
    settings = json.loads((guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8"))
    (line,) = _builds(guide)
    assert line[1:] == (
        "build", "--select", "stg_shop__payments", "weekly",
        "--target", "dev", "--defer", "--state", settings["state_dir"],
    )  # fmt: skip


# ---------------------------------------------------------------- the order


def test_build_and_turn_pages_wait_for_every_file(guide: Guide) -> None:
    _clean(guide)
    files = guide_files.preview_files(_work(guide))
    for n, item in enumerate(files[:-1]):
        url = _url(f"file_{item.kind}", n)
        guide.get(url)
        _post(guide, url, {})
    last = _url(f"file_{files[-1].kind}", len(files) - 1)
    for url in ("/guide/add/area", BUILD, "/guide/add/look", "/guide/add/review"):
        assert _goes_to(guide, url) == last, url
    assert _builds(guide) == []
    # The file pages stay open, and a POST to the build page builds nothing.
    guide.get(last)
    assert _post(guide, BUILD, {"run": "x"}) == last
    assert _builds(guide) == []


def test_turn_pages_wait_for_a_build_that_passed(guide: Guide) -> None:
    _clean(guide)
    _write_all(guide)
    guide.get("/guide/add/area")
    assert _goes_to(guide, "/guide/add/look") == BUILD
    guide.runner.build = "failed"
    _build(guide)
    for url in ("/guide/add/look", "/guide/add/commit", "/guide/add/dashboards"):
        assert _goes_to(guide, url) == BUILD, url
    guide.runner.build = "ok"
    _build(guide)
    root = guide.get("/guide/add/look")
    # Every file is new: `git diff` would show nothing (see below).
    assert _commands(root)[1:] == ["git status"]
    guide.get("/guide/add/dashboards")


def test_a_new_paste_closes_the_turn_pages_again(guide: Guide) -> None:
    """The build of the old work does not open the turn pages of a new one.

    Each write makes a new parse, and a build result with an old stamp is dropped.
    """
    _clean(guide)
    _write_all(guide)
    _build(guide)
    guide.get("/guide/add/review")
    # Another script: its files are new. The files of the old work are on
    # disk now, and the add job writes only new files.
    _paste(guide, SEED, "weekly")
    _pick_if_offered(guide, "models/marts/marketing")
    # The branch of the tool has the old files: the work goes on that branch.
    _post(guide, BRANCH, {})
    session = _work(guide).session
    assert session is not None
    _answer_the_rest(session)
    assert add_turn_text(_work(guide), _state(guide)) is None
    first = guide_files.preview_files(_work(guide))[0]
    assert _goes_to(guide, "/guide/add/review") == _url(f"file_{first.kind}", 0)
    _write_all(guide)
    assert _goes_to(guide, "/guide/add/review") == BUILD


def test_a_written_file_deleted_by_hand_locks_the_build_page_again(guide: Guide) -> None:
    """The build needs every file on disk as the tool wrote it."""
    _clean(guide)
    files = guide_files.preview_files(_work(guide))
    for n, item in enumerate(files):
        key = f"file_{item.kind}"
        guide.get(f"/guide/add/{key}?n={n}")
        _post(guide, f"/guide/add/{key}?n={n}", {})
    assert guide.client.get("/guide/add/build").status_code == 200
    (guide.project / files[0].path).unlink()
    response = guide.client.get("/guide/add/build")
    assert response.status_code == 303
    assert response.headers["Location"] == f"/guide/add/file_{files[0].kind}?n=0"


# ---------------------------------------------------------------- the truth of git
#
# The persona round (2026-12-04, finding 1): page 40 said "You pushed your
# branch" while git showed 7 files not committed, and the rail marked Commit
# and Push done when the person only clicked Next. Each your-turn page and the
# rail say only what git shows.

TURN = ("look", "commit", "push", "review", "dashboards")


def _ready_for_turn(guide: Guide) -> list[str]:
    _clean(guide)
    paths = _write_all(guide)
    _build(guide)
    return paths


def _rail(root: El) -> dict[str, str]:
    """The state of each your-turn step of the rail, by page key."""
    states: dict[str, str] = {}
    for step in root.all(has("data-step")):
        key = step.all(has("data-copy"))[0].attrs["data-copy"]
        for page in TURN:
            if key == f"page.turn.{page}.title":
                states[page] = step.attrs["data-state"]
    return states


def _branch(guide: Guide) -> str:
    return _out(guide.project, "branch", "--show-current")


def _commit_written(guide: Guide, paths: list[str]) -> None:
    _git(guide.project, "add", "--", *paths)
    _git(guide.project, "commit", "-q", "-m", "work")


def _work_notes(root: El) -> list[str]:
    (work,) = root.all(has("data-work"))
    keys = [e.attrs["data-copy"] for e in work.all(has("data-copy"))]
    notes = ("frame.work.note", "frame.work.committed", "frame.work.pushed")
    return [k for k in keys if k in notes]


def test_rail_marks_commit_and_push_to_do_until_git_shows_them(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    for page in TURN[:-1]:
        guide.get(f"/guide/add/{page}")
    root = guide.get("/guide/add/dashboards")
    # Next was clicked on each page, and git shows no commit: to do, not done.
    assert _rail(root) == {
        "look": "done",
        "commit": "todo",
        "push": "todo",
        "review": "todo",
        "dashboards": "current",
    }
    todo = [s for s in root.all(has("data-step")) if s.attrs["data-state"] == "todo"]
    for step in todo:
        assert _texts(step, "frame.rail.todo") == [copy.text("frame.rail.todo")]
    _commit_written(guide, paths)
    root = guide.get("/guide/add/dashboards")
    assert _rail(root)["commit"] == "done"
    assert _rail(root)["push"] == "todo"
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    root = guide.get("/guide/add/dashboards")
    assert _rail(root) == {
        "look": "done",
        "commit": "done",
        "push": "done",
        "review": "done",
        "dashboards": "current",
    }


def test_rail_takes_a_commit_of_other_files_for_no_commit(guide: Guide) -> None:
    """Committed means: the written files are in a commit, not any commit."""
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths[:1])
    root = guide.get("/guide/add/review")
    assert _rail(root)["commit"] == "todo"
    # A push of that commit is not a push of the work.
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    assert _rail(guide.get("/guide/add/review"))["push"] == "todo"


def test_a_written_file_that_git_shows_changed_is_not_committed(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    assert _rail(guide.get("/guide/add/review"))["push"] == "done"
    # The file stays on disk as the tool wrote it; git shows a change to it.
    _git(guide.project, "rm", "-q", "--cached", paths[-1])
    root = guide.get("/guide/add/review")
    assert _rail(root)["commit"] == "todo"
    assert _rail(root)["push"] == "todo"
    assert _texts(guide.get("/guide/add/commit"), "page.turn.commit.done") == []


def test_written_files_that_git_ignores_are_not_committed(guide: Guide) -> None:
    """Git shows no change for an ignored file, and no commit holds it."""
    paths = _ready_for_turn(guide)
    exclude = guide.project / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as handle:
        handle.write("".join(f"/{path}\n" for path in paths))
    root = guide.get("/guide/add/review")
    assert _rail(root)["commit"] == "todo"
    assert _texts(guide.get("/guide/add/commit"), "page.turn.commit.done") == []


def test_a_push_then_a_new_commit_is_not_pushed(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    (guide.project / "notes.txt").write_text("x\n", encoding="utf-8")
    _git(guide.project, "add", "notes.txt")
    _git(guide.project, "commit", "-q", "-m", "more")
    root = guide.get("/guide/add/review")
    assert _rail(root)["push"] == "todo"
    assert _texts(root, "page.turn.review.not_pushed")


def test_review_page_claims_a_push_only_when_git_shows_it(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    root = guide.get("/guide/add/review")
    assert _texts(root, "page.turn.review.lead") == []
    assert _texts(root, "page.turn.review.not_pushed") == [copy.text("page.turn.review.not_pushed")]
    assert "You pushed" not in squash(page_body(root).text())
    _commit_written(guide, paths)
    assert _texts(guide.get("/guide/add/review"), "page.turn.review.lead") == []
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    root = guide.get("/guide/add/review")
    assert _texts(root, "page.turn.review.lead") == [copy.text("page.turn.review.lead")]
    assert _texts(root, "page.turn.review.not_pushed") == []


def test_header_and_your_work_follow_the_commit_and_the_push(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    branch = _branch(guide)
    root = guide.get("/guide/add/commit")
    count = str(len(paths))
    assert pill(root) == copy.text("frame.branch.work", branch=branch, count=count)
    assert _work_notes(root) == ["frame.work.note"]
    # The page says what the header shows after the commit.
    (check,) = _texts(root, "page.turn.commit.check")
    after = copy.text("frame.branch.ahead.one", branch=branch)
    assert check == copy.text("page.turn.commit.check", pill=after)
    _commit_written(guide, paths)
    root = guide.get("/guide/add/push")
    assert pill(root) == after
    assert _work_notes(root) == ["frame.work.committed"]
    (check,) = _texts(root, "page.turn.push.check")
    clean = copy.text("frame.branch.clean", branch=branch)
    pushed = copy.text("frame.work.pushed")
    assert check == copy.text("page.turn.push.check", pill=clean, note=pushed)
    _git(guide.project, "push", "-q", "-u", "origin", branch)
    root = guide.get("/guide/add/push")
    assert pill(root) == clean
    assert _work_notes(root) == ["frame.work.pushed"]


def test_commit_and_push_pages_say_done_when_git_shows_it(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    root = guide.get("/guide/add/commit")
    assert _texts(root, "page.turn.commit.done") == []
    assert _texts(root, "page.turn.commit.fail") == [copy.text("page.turn.commit.fail")]
    root = guide.get("/guide/add/push")
    assert _texts(root, "page.turn.push.first") == [copy.text("page.turn.push.first")]
    assert _texts(root, "page.turn.push.done") == []
    _commit_written(guide, paths)
    root = guide.get("/guide/add/commit")
    assert _texts(root, "page.turn.commit.done") == [copy.text("page.turn.commit.done")]
    # Not "This branch has no changes to commit": the work is in a commit.
    assert _texts(root, "git.turn.nothing") == []
    assert _texts(root, "page.turn.commit.check") == []
    root = guide.get("/guide/add/push")
    assert _texts(root, "page.turn.push.first") == []
    assert _texts(root, "page.turn.push.fail") == [copy.text("page.turn.push.fail")]
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    root = guide.get("/guide/add/push")
    assert _texts(root, "page.turn.push.done") == [copy.text("page.turn.push.done")]
    assert _texts(root, "page.turn.push.check") == []


# ---------------------------------------------------------------- the folder (finding 2)


def test_each_command_page_starts_with_the_folder_of_the_project(guide: Guide) -> None:
    _ready_for_turn(guide)
    folder = "cd " + shlex.quote(str(guide.project.resolve()))
    for page in ("look", "commit", "push"):
        root = guide.get(f"/guide/add/{page}")
        commands = _commands(root)
        assert commands[0] == folder, page
        assert folder.startswith("cd /"), page
        assert _texts(root, "page.turn.cd") == [copy.text("page.turn.cd")], page
    assert _texts(guide.get("/guide/add/look"), "page.turn.look.fail") == [
        copy.text("page.turn.look.fail")
    ]


# ---------------------------------------------------------------- new files (finding 3)


def test_look_page_gives_no_diff_for_new_files_only(guide: Guide) -> None:
    """`git diff` shows nothing for a file that git does not track yet."""
    _ready_for_turn(guide)
    root = guide.get("/guide/add/look")
    assert _commands(root)[1:] == ["git status"]
    assert _texts(root, "page.turn.look.new_files") == [copy.text("page.turn.look.new_files")]
    assert _texts(root, "page.turn.look.check") == [copy.text("page.turn.look.check")]


# ---------------------------------------------------------------- the note of Your work


def test_your_work_has_no_note_on_a_clean_branch_with_no_commit(guide: Guide) -> None:
    """A new branch with no change: no "Not committed" note, and no "Pushed" note."""
    _clean(guide)
    root = guide.get("/guide/")
    assert _work_notes(root) == []
