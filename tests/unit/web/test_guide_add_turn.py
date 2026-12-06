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
import os
import shlex
import subprocess
from pathlib import Path

import pytest
from tests.unit.web.test_guide_add_files import (
    BRANCH,
    CLEAN,
    DECLARED,
    SEED,
    TWO_KEYS,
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
from tests.unit.web.test_guide_routes import (
    El,
    Guide,
    _git,
    has,
    page_body,
    parse,
    pill,
    squash,
)

from dbtw.core import copy
from dbtw.core.exists import ExistingMeasure
from dbtw.core.gitops import CONFIG_COMMANDS, Change
from dbtw.web import guide_files
from dbtw.web.guide import Team, _tree
from dbtw.web.guide_add import add_job, add_turn_text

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


def _clean_lines(built: bool, key: bool = True) -> list[str]:
    """The summary of the `_clean` work: two models, no seed, the sources file
    and the team file of its source, the key test of weekly (`key`), the key
    line of each model whose key is not known, then the build line.

    The key card of stg_shop__payments keeps its proposed answer, "I do not
    know", so it has a key line. Without the key test of weekly (`key` is
    False), weekly has one too, in name order (persona round 4, U6: the key
    lines stand together, and each names its model).
    """
    check = (
        copy.text("add.summary.built", built="5", passed="8")
        if built
        else copy.text("add.summary.not_built")
    )
    team = "models/staging/shop/_shop__sources.yml"
    return [
        copy.text("add.summary.model", model="stg_shop__payments", folder="models/staging/shop"),
        copy.text("add.summary.model", model="weekly", folder="models/marts/marketing"),
        copy.text("add.summary.sources", path="models/staging/shop/sources.yml"),
        copy.text("add.summary.sources.team", source="shop", files=team),
        *(
            [copy.text("add.summary.key_test", model="weekly", columns="customer_id")]
            if key
            else []
        ),
        copy.text("add.summary.key_unknown", model="stg_shop__payments"),
        *([] if key else [copy.text("add.summary.key_unknown", model="weekly")]),
        check,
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
    assert unknown == "No key test for weekly: the key is not known."
    # One key line for each model whose key is not known, in name order.
    assert lines == _clean_lines(built=True, key=False)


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
        copy.text("add.summary.key_test", model="stg_weekly", columns="id"),
        copy.text("add.summary.built", built="5", passed="8"),
    ]


# ---------------------------------------------------------------- the commit page


def test_commit_page_lists_each_written_path(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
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


def test_build_page_says_that_other_tables_come_from_production(guide: Guide) -> None:
    """The build uses `--defer --state`: a table that the job did not build is
    read in production (persona round 2, R16)."""
    _clean(guide)
    _write_all(guide)
    root = guide.get(BUILD)
    assert _texts(root, "page.build.defer") == [copy.text("page.build.defer")]
    assert "production" in copy.text("page.build.defer")


def test_one_word_for_the_main_branch_of_the_team() -> None:
    """The terms say "main branch of your team"; no text says "accepted copy"."""
    assert [key for key, text in copy.COPY.items() if "accepted copy" in text] == []
    assert "main branch of your team" in copy.text("page.turn.dashboards.step.2")
    assert "main branch of your team" in copy.text("page.turn.dashboards.step.3")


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
    assert _commands(root)[1:] == ["git status -uall"]
    guide.get("/guide/add/review")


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


def test_a_written_file_changed_by_hand_builds_again(guide: Guide) -> None:
    """After a change by hand, the turn pages wait for a new build, and "Build
    now" builds the changed file (feature W16-1: build again in the guide)."""
    _clean(guide)
    files = _write_all(guide)
    _build(guide)
    guide.get("/guide/add/look")
    weekly = guide.project / "models/marts/marketing/weekly.sql"
    weekly.write_text(weekly.read_text(encoding="utf-8") + "-- my change\n", encoding="utf-8")
    # The guide parses again (the file is newer than its map): the old build
    # has the old stamp, so the turn pages go to the build page, not to a file page.
    assert _goes_to(guide, "/guide/add/look") == BUILD
    assert add_job(_work(guide)).build_select == ("stg_shop__payments", "weekly")
    _build(guide)
    assert _builds(guide)[-1][2:5] == ("--select", "stg_shop__payments", "weekly")
    guide.get("/guide/add/look")
    assert _work(guide).written == files


# ---------------------------------------------------------------- the rows after the build


def _shows(guide: Guide) -> list[tuple[str, ...]]:
    return [c for c in guide.runner.calls if c[0] != "git" and c[1] == "show"]


def _samples(root: El) -> list[El]:
    return page_body(root).all(has("data-sample"))


def _table(sample: El) -> list[list[str]]:
    """The header row, then each row, of the table of one sample."""
    return [
        [squash(cell.text()) for cell in row.all(lambda e: e.tag in ("th", "td"))]
        for row in sample.all(lambda e: e.tag == "tr")
    ]


def _model(sample: El) -> str:
    (name,) = sample.all(has("data-model"))
    return squash(name.text())


def test_a_passed_build_shows_the_first_rows_of_each_end_model(guide: Guide) -> None:
    """weekly is the end model: no model of the work reads it. stg_shop__payments
    (read by weekly) shows no rows. dbt show reads the relation that the build
    made, with the target and the production folder of the build."""
    _clean(guide)
    _write_all(guide)
    _build(guide)
    (show,) = _shows(guide)
    (build,) = _builds(guide)
    assert show[1:6] == ("show", "--inline", "select * from {{ ref('weekly') }}", "--limit", "5")
    # The same target and the same defer flags as the build.
    assert show[-5:] == build[-5:]
    assert build[-5:-3] == ("--target", "dev")
    assert build[-3] == "--defer"
    root = guide.get(BUILD)
    assert _texts(root, "page.build.rows.lead") == [copy.text("page.build.rows.lead")]
    (sample,) = _samples(root)
    assert _model(sample) == "weekly"
    assert _table(sample) == [["customer_id", "total"], ["7", "12.5"], ["9", "null"]]
    # The table follows the summary of the build.
    text = squash(page_body(root).text())
    assert text.index(copy.text("run.summary.ok", built="5", passed="8")) < text.index(
        copy.text("page.build.rows.lead")
    )


def test_a_failed_dbt_show_shows_the_dbt_text_and_next_stays_open(guide: Guide) -> None:
    _clean(guide)
    _write_all(guide)
    guide.runner.show = "fail"
    _build(guide)
    root = guide.get(BUILD)
    (sample,) = _samples(root)
    assert _model(sample) == "weekly"
    detail = "Binder Error: Table weekly does not exist"
    assert _texts(sample, "run.fail.show") == [copy.text("run.fail.show", detail=detail)]
    assert _table(sample) == []
    guide.get("/guide/add/look")


def test_an_end_model_with_no_rows_says_so(guide: Guide) -> None:
    _clean(guide)
    _write_all(guide)
    guide.runner.show_rows = []
    _build(guide)
    (sample,) = _samples(guide.get(BUILD))
    assert _texts(sample, "page.build.rows.none") == [copy.text("page.build.rows.none")]
    assert _table(sample) == []


@pytest.mark.parametrize("how", ["failed", "empty"])
def test_a_build_that_did_not_pass_shows_no_rows(guide: Guide, how: str) -> None:
    _clean(guide)
    _write_all(guide)
    guide.runner.build = how
    _build(guide)
    root = guide.get(BUILD)
    assert _shows(guide) == []
    assert _samples(root) == []
    assert _texts(root, "page.build.rows.lead") == []


def test_the_rows_go_with_the_build_that_read_them(guide: Guide) -> None:
    """A later build that fails drops the rows of the build before it."""
    _clean(guide)
    _write_all(guide)
    _build(guide)
    assert len(_samples(guide.get(BUILD))) == 1
    guide.runner.build = "failed"
    _build(guide)
    assert _samples(guide.get(BUILD)) == []
    assert len(_shows(guide)) == 1


def test_the_job_samples_only_the_end_models_after_every_file_is_written(guide: Guide) -> None:
    _clean(guide)
    work = _work(guide)
    assert add_job(work).sample == ()
    _write_all(guide)
    assert add_job(work).sample == ("weekly",)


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
    notes = (
        "frame.work.note",
        "frame.work.committed",
        "frame.work.pushed",
        "frame.work.pushed.folder",
    )
    return [k for k in keys if k in notes]


def test_rail_marks_commit_and_push_to_do_until_git_shows_them(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    for page in TURN[:-2]:
        guide.get(f"/guide/add/{page}")
    root = guide.get("/guide/add/review")
    # Next was clicked on each page, and git shows no commit: to do, not done.
    # The dashboards page waits for the answer of the review page (round 6, X2).
    assert _rail(root) == {
        "look": "done",
        "commit": "todo",
        "push": "todo",
        "review": "current",
        "dashboards": "locked",
    }
    todo = [s for s in root.all(has("data-step")) if s.attrs["data-state"] == "todo"]
    for step in todo:
        assert _texts(step, "frame.rail.todo") == [copy.text("frame.rail.todo")]
    _commit_written(guide, paths)
    root = guide.get("/guide/add/review")
    assert _rail(root)["commit"] == "done"
    assert _rail(root)["push"] == "todo"
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    assert _post(guide, "/guide/add/review", {}) == "/guide/add/dashboards"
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
    after = copy.text("frame.branch.saved", branch=branch)
    assert check == copy.text("page.turn.commit.check", pill=after)
    _commit_written(guide, paths)
    root = guide.get("/guide/add/push")
    assert pill(root) == after
    assert _work_notes(root) == ["frame.work.committed"]
    (check,) = _texts(root, "page.turn.push.check")
    # The origin of these tests is a folder: the push goes there, not to a git site.
    clean = copy.text("frame.branch.pushed.folder", branch=branch, default="main")
    pushed = copy.text("frame.work.pushed.folder")
    assert check == copy.text("page.turn.push.check", pill=clean, note=pushed)
    _git(guide.project, "push", "-q", "-u", "origin", branch)
    root = guide.get("/guide/add/push")
    assert pill(root) == clean
    assert _work_notes(root) == ["frame.work.pushed.folder"]


def test_commit_and_push_pages_say_done_when_git_shows_it(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    root = guide.get("/guide/add/commit")
    assert _texts(root, "page.turn.commit.done") == []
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
    # The origin of these tests is a folder: no password hint (persona round 5, V7).
    assert _texts(root, "page.turn.push.fail.key") == [copy.text("page.turn.push.fail.key")]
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
    assert _commands(root)[1:] == ["git status -uall"]
    assert _texts(root, "page.turn.look.new_files") == [copy.text("page.turn.look.new_files")]
    assert _texts(root, "page.turn.look.check") == [copy.text("page.turn.look.check")]


# ---------------------------------------------------------------- the note of Your work


def test_your_work_has_no_note_on_a_clean_branch_with_no_commit(guide: Guide) -> None:
    """A new branch with no change: no "Not committed" note, and no "Pushed" note."""
    _clean(guide)
    root = guide.get("/guide/")
    assert _work_notes(root) == []


# ---------------------------------------------------------------- persona round 2
#
# R1: the review page says where and how to open the pull request. R2: the
# tree shows the team's project as git shows the default branch. R8: the
# strip says in plain words where the work is. R15: the dashboards page says
# what the tool cannot know, where the tables go, and what is left.

GITHUB = "git@github.com:acme/shop.git"
# The git commands that only read. The review page runs no other command:
# no fetch, no push, and no call to the site.
READ_ONLY = {"branch", "status", "rev-parse", "rev-list", "ls-tree", "symbolic-ref", "remote"}


def _pushed(guide: Guide) -> str:
    """The work of `_ready_for_turn`, committed and pushed to the bare origin. Gives the branch."""
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    branch = _branch(guide)
    _git(guide.project, "push", "-q", "-u", "origin", branch)
    return branch


def _accepted(guide: Guide, branch: str) -> None:
    """The team accepts the branch into main on origin, and the person fetches."""
    _git(guide.project, "push", "-q", "origin", f"{branch}:main")
    _git(guide.project, "fetch", "-q", "origin")


def _said(root: El, key: str) -> list[str]:
    return [squash(e.text()) for e in page_body(root).all(has("data-copy", key))]


def _ask(root: El) -> str:
    (card,) = page_body(root).all(has("data-ask"))
    return card.attrs["data-ask"]


def test_review_page_gives_the_link_that_opens_a_pull_request_on_github(guide: Guide) -> None:
    branch = _pushed(guide)
    _git(guide.project, "remote", "set-url", "origin", GITHUB)
    guide.runner.calls.clear()
    root = guide.get("/guide/add/review")
    assert _ask(root) == "site"
    (link,) = page_body(root).all(has("data-project", "link"))
    assert link.text() == f"https://github.com/acme/shop/compare/main...{branch}?expand=1"
    names = {"branch": branch, "default": "main"}
    assert _said(root, "page.turn.review.into") == [copy.text("page.turn.review.into", **names)]
    assert _said(root, "page.turn.review.link") == [copy.text("page.turn.review.link", **names)]
    assert _said(root, "page.turn.review.check") == [
        copy.text("page.turn.review.check", state="Open", **names)
    ]
    assert _said(root, "page.turn.review.fail") == [copy.text("page.turn.review.fail", **names)]
    assert _said(root, "page.turn.review.accept") == [
        copy.text("page.turn.review.accept", default="main")
    ]
    # A known site needs no steps in plain words, and it is not GitLab.
    assert _said(root, "page.turn.review.step.1") == []
    assert _said(root, "page.turn.review.gitlab") == []
    # The page only reads git: no fetch, no push, no call to the site.
    used = {c[1] for c in guide.runner.calls if c[0] == "git"}
    assert used <= READ_ONLY, used - READ_ONLY


def test_review_page_on_gitlab_says_merge_request(guide: Guide) -> None:
    branch = _pushed(guide)
    _git(guide.project, "remote", "set-url", "origin", "git@gitlab.com:acme/data/shop.git")
    root = guide.get("/guide/add/review")
    (link,) = page_body(root).all(has("data-project", "link"))
    assert link.text().startswith("https://gitlab.com/acme/data/shop/-/merge_requests/new?")
    assert branch.replace("/", "%2F") in link.text()
    assert _said(root, "page.turn.review.gitlab") == [copy.text("page.turn.review.gitlab")]


def test_review_page_with_a_folder_origin_gives_the_steps_in_plain_words(guide: Guide) -> None:
    branch = _pushed(guide)
    root = guide.get("/guide/add/review")
    assert _ask(root) == "folder"
    assert page_body(root).all(has("data-project", "link")) == []
    assert _said(root, "page.turn.review.folder") == [copy.text("page.turn.review.folder")]
    names = {"branch": branch, "default": "main"}
    assert [_said(root, f"page.turn.review.step.{n}") for n in (1, 2, 3)] == [
        [copy.text("page.turn.review.step.1")],
        [copy.text("page.turn.review.step.2", **names)],
        [copy.text("page.turn.review.step.3", **names)],
    ]
    assert _said(root, "page.turn.review.accept") == [
        copy.text("page.turn.review.accept", default="main")
    ]


def test_review_page_with_an_unknown_site_names_only_its_host(guide: Guide) -> None:
    _pushed(guide)
    _git(
        guide.project, "remote", "set-url", "origin", "https://dana:token@git.acme.internal/d/s.git"
    )
    root = guide.get("/guide/add/review")
    assert _ask(root) == "unknown"
    assert _said(root, "page.turn.review.unknown") == [
        copy.text("page.turn.review.unknown", host="git.acme.internal")
    ]
    assert "token" not in page_body(root).text()
    assert _said(root, "page.turn.review.step.3")


def test_review_page_before_the_push_still_says_where_to_go(guide: Guide) -> None:
    """The steps show before the push too: the warning says to push first."""
    _ready_for_turn(guide)
    _git(guide.project, "remote", "set-url", "origin", GITHUB)
    root = guide.get("/guide/add/review")
    assert _texts(root, "page.turn.review.not_pushed")
    assert _ask(root) == "site"


def _tree_names(root: El) -> list[str]:
    (tree,) = [t for t in root.all(has("class", "tree")) if "data-tree-yours" not in t.attrs]
    return [squash(e.text(skip=has("data-tag"))) for e in tree.all(has("data-project", "name"))]


def _yours(root: El) -> dict[str, list[str]]:
    found = root.all(has("data-tree-yours"))
    if not found:
        return {}
    (group,) = found
    rows = group.all(lambda e: e.attrs.get("class", "").split(" ")[0] == "file")
    return {
        squash(r.text(skip=has("data-tag"))): [t.attrs["data-tag"] for t in r.all(has("data-tag"))]
        for r in rows
    }


def test_tree_shows_the_default_branch_and_the_new_files_apart(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    models = sorted(p for p in paths if p.endswith(".sql") and p.startswith("models/"))
    names = [p.rsplit("/", 1)[1] for p in models]
    root = guide.get("/guide/add/look")
    assert not set(names) & set(_tree_names(root))
    # Git does not track the written files yet: they are on no branch, only
    # in Your work (persona round 4, U8).
    assert _yours(root) == {}
    assert _texts(root, "frame.tree.from") == [copy.text("frame.tree.from", default="main")]
    assert _texts(root, "frame.tree.yours.note") == []
    # A local commit and a push do not put the files in the team's project.
    _commit_written(guide, paths)
    root = guide.get("/guide/add/push")
    assert _yours(root) == {p: [] for p in sorted(paths)}
    assert _texts(root, "frame.tree.yours.note") == [
        copy.text("frame.tree.yours.note", default="main")
    ]
    branch = _branch(guide)
    _git(guide.project, "push", "-q", "-u", "origin", branch)
    root = guide.get("/guide/add/review")
    assert _yours(root) == {p: [] for p in sorted(paths)}
    assert not set(names) & set(_tree_names(root))
    # Git shows them in main: they are the team's project now.
    _accepted(guide, branch)
    root = guide.get("/guide/add/review")
    assert _yours(root) == {}
    # The fake parse of these tests keeps the old project map, so the new
    # models are not in the tree here; `test_tree_lists_a_file_only_when_...`
    # checks the tree with a file that the map has.
    assert names


def test_tree_lists_a_file_only_when_the_default_branch_has_it(guide: Guide) -> None:
    """A file of the project map that main lacks is in the second group, not the tree."""
    guide.ready()
    project_map = _state(guide).project_map
    assert project_map is not None
    lacked = "models/marts/marketing/fct_orders.sql"
    every = {node.path for node in project_map.nodes.values() if node.path}
    team = Team("main", frozenset(every - {lacked}), 1, frozenset({lacked}))
    lines, yours = _tree(project_map, (), (), team)
    names = [name for kind, name, _lit, _change in lines if kind == "file"]
    assert "fct_orders.sql" not in names
    assert "dim_customers.sql" in names
    assert yours == [(lacked, None)]
    # Without a default branch, each file of the map is in the tree.
    lines, yours = _tree(project_map, (), (), None)
    assert "fct_orders.sql" in [name for _kind, name, _lit, _change in lines]
    assert yours == []


def test_tree_without_a_default_branch_says_it_shows_the_files_on_disk(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _git(guide.project, "remote", "set-head", "origin", "-d")
    _state(guide).default_branch.name = None
    root = guide.get("/guide/")
    assert _texts(root, "frame.tree.unknown") == [copy.text("frame.tree.unknown")]
    assert _yours(root) == {}
    assert _texts(root, "frame.tree.from") == []
    # Each file of the project map shows, with its mark from git.
    assert "fct_orders.sql" in _tree_names(root)
    assert paths


def test_strip_says_where_the_work_is_in_plain_words(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    branch = _branch(guide)
    root = guide.get("/guide/add/commit")
    assert pill(root) == copy.text("frame.branch.work", branch=branch, count=str(len(paths)))
    _commit_written(guide, paths)
    # One save of many files: no count of saves (R8).
    assert pill(guide.get("/guide/add/push")) == copy.text("frame.branch.saved", branch=branch)
    _git(guide.project, "push", "-q", "-u", "origin", branch)
    # The origin of these tests is a folder.
    waiting = copy.text("frame.branch.pushed.folder", branch=branch, default="main")
    assert pill(guide.get("/guide/add/review")) == waiting
    assert pill(guide.get("/guide/")) == waiting
    _accepted(guide, branch)
    same = copy.text("frame.branch.same", branch=branch, default="main")
    assert pill(guide.get("/guide/add/review")) == same
    _git(guide.project, "switch", "-q", "main")
    _git(guide.project, "merge", "-q", "--ff-only", "origin/main")
    assert pill(guide.get("/guide/")) == copy.text("frame.branch.clean", branch="main")


def _prod_schema(guide: Guide, schema: str, drop: str = "") -> None:
    """Give the production project map the schema `schema`, without the nodes of folder `drop`."""
    settings = json.loads((guide.project / ".dbtw" / "settings.json").read_text(encoding="utf-8"))
    manifest = Path(settings["state_dir"]) / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    nodes = {}
    for key, node in data["nodes"].items():
        if drop and node.get("original_file_path", "").startswith(drop + "/"):
            continue
        nodes[key] = {**node, "schema": schema}
    data["nodes"] = nodes
    manifest.write_text(json.dumps(data), encoding="utf-8")


def test_dashboards_page_names_the_production_schema_and_what_is_left(guide: Guide) -> None:
    _said_open(guide)
    _prod_schema(guide, "analytics")
    root = guide.get("/guide/add/dashboards")
    # Only the end table weekly: the clean copy is not for a dashboard (round 5, V3).
    assert _said(root, "page.turn.dashboards.where.table") == [
        copy.text(
            "page.turn.dashboards.where.table",
            folder="models/marts/marketing",
            relation="guide_shop.analytics",
            name="weekly",
        ),
    ]
    assert _said(root, "page.turn.dashboards.schedule") == [
        copy.text("page.turn.dashboards.schedule")
    ]
    assert _said(root, "page.turn.dashboards.done") == [copy.text("page.turn.dashboards.done")]


def test_dashboards_page_without_a_production_folder_asks_the_team(guide: Guide) -> None:
    _said_open(guide)
    _prod_schema(guide, "analytics", drop="models/marts/marketing")
    root = guide.get("/guide/add/dashboards")
    assert _said(root, "page.turn.dashboards.where.unknown.table") == [
        copy.text(
            "page.turn.dashboards.where.unknown.table",
            folder="models/marts/marketing",
            name="weekly",
        )
    ]
    assert _said(root, "page.turn.dashboards.where.table") == []


# ---------------------------------------------------------------- the branch page (W5 rule)


def _next(root: El) -> El:
    (link,) = page_body(root).all(has("data-link", "next"))
    return link


def _primaries(root: El) -> list[El]:
    return page_body(root).all(lambda e: "primary" in e.attrs.get("class", "").split())


def test_branch_page_locks_next_until_the_branch_starts(guide: Guide) -> None:
    """One action, one primary button: Next opens only after Start the branch."""
    _paste(guide, CLEAN, "weekly")
    _pick_if_offered(guide, "models/marts/marketing")
    root = guide.get(BRANCH)
    assert "href" not in _next(root).attrs
    assert "primary" not in _next(root).attrs.get("class", "").split()
    assert len(_primaries(root)) == 1
    assert _texts(root, "page.branch.next_locked") == [copy.text("page.branch.next_locked")]
    # The page after it does not open by its address either.
    sql = "/guide/add/sql?n=0"
    assert DECLARED["sql"].repeat is not None
    assert _goes_to(guide, sql) == BRANCH
    _post(guide, BRANCH, {})
    root = guide.get(BRANCH)
    assert _next(root).attrs.get("href")
    assert [e.attrs.get("data-link") for e in _primaries(root)] == ["next"]
    assert _texts(root, "page.branch.next_locked") == []
    assert guide.client.get(sql).status_code == 200


# ---------------------------------------------------------------- persona round 3
#
# Q4 cause: the guide read only the fetch URL of origin, and a push goes to
# the push URL. T2: "No file is changed" after the commit. T4: no way to
# check that the pull request is open, and an amber header. T7: a new table
# is on no dashboard. T8: the summary left out the reuse, the sources file
# and the key test. T9: the author of the commit. T10: help to open a terminal.


def _split_origin(guide: Guide, fetch: str, push: str) -> None:
    _git(guide.project, "remote", "set-url", "origin", fetch)
    _git(guide.project, "remote", "set-url", "--push", "origin", push)


def _folder_origin(guide: Guide) -> str:
    return _out(guide.project, "remote", "get-url", "origin")


def test_review_page_reads_the_push_url_for_the_link(guide: Guide) -> None:
    """P2: the fetch URL is GitHub and the push URL a folder. The push went to the folder."""
    branch = _pushed(guide)
    folder = _folder_origin(guide)
    _split_origin(guide, GITHUB, folder)
    root = guide.get("/guide/add/review")
    assert _ask(root) == "folder"
    assert page_body(root).all(has("data-project", "link")) == []
    assert _said(root, "page.turn.where") == [
        copy.text("page.turn.where", fetch="github.com/acme/shop.git", push=folder)
    ]
    # The reverse: a push to GitHub gives the GitHub link.
    _split_origin(guide, folder, GITHUB)
    root = guide.get("/guide/add/review")
    assert _ask(root) == "site"
    (link,) = page_body(root).all(has("data-project", "link"))
    assert link.text() == f"https://github.com/acme/shop/compare/main...{branch}?expand=1"


def test_review_and_push_pages_say_nothing_of_two_urls_when_they_are_one(guide: Guide) -> None:
    _pushed(guide)
    _git(guide.project, "remote", "set-url", "origin", GITHUB)
    assert _said(guide.get("/guide/add/review"), "page.turn.where") == []
    assert _said(guide.get("/guide/add/push"), "page.turn.where") == []


def test_push_page_says_where_the_push_goes_when_the_urls_differ(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    folder = _folder_origin(guide)
    _split_origin(guide, GITHUB, folder)
    root = guide.get("/guide/add/push")
    assert _said(root, "page.turn.where") == [
        copy.text("page.turn.where", fetch="github.com/acme/shop.git", push=folder)
    ]


def test_header_claims_the_git_site_only_for_a_push_url_of_a_git_site(guide: Guide) -> None:
    branch = _pushed(guide)
    folder = _folder_origin(guide)
    _split_origin(guide, GITHUB, folder)
    root = guide.get("/guide/add/review")
    assert pill(root) == copy.text("frame.branch.pushed.folder", branch=branch, default="main")
    assert "git site" not in pill(root)
    assert _work_notes(root) == ["frame.work.pushed.folder"]
    _split_origin(guide, folder, GITHUB)
    root = guide.get("/guide/add/review")
    assert pill(root) == copy.text("frame.branch.pushed", branch=branch, default="main")
    assert _work_notes(root) == ["frame.work.pushed"]


def _pill_class(root: El) -> str:
    (element,) = root.all(has("data-pill"))
    return element.attrs["class"]


def test_waiting_header_is_a_normal_state_that_says_what_it_waits_for(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    assert _pill_class(guide.get("/guide/add/push")) == "pill work"
    _commit_written(guide, paths)
    assert _pill_class(guide.get("/guide/add/push")) == "pill work"
    _git(guide.project, "push", "-q", "-u", "origin", _branch(guide))
    root = guide.get("/guide/add/review")
    # Not amber: the work is on the git site, and nothing is wrong.
    assert _pill_class(root) == "pill wait"
    pushed = copy.text("frame.branch.pushed", branch="b", default="main")
    assert "not yet" not in pushed
    assert "on the git site" in pushed


def test_review_page_says_how_to_check_that_the_pull_request_is_open(guide: Guide) -> None:
    branch = _pushed(guide)
    _git(guide.project, "remote", "set-url", "origin", GITHUB)
    root = guide.get("/guide/add/review")
    names = {"branch": branch, "default": "main"}
    assert _said(root, "page.turn.review.check") == [
        copy.text("page.turn.review.check", state="Open", **names)
    ]
    # Azure DevOps names an open pull request "Active".
    _git(guide.project, "remote", "set-url", "origin", "https://dev.azure.com/acme/data/_git/shop")
    root = guide.get("/guide/add/review")
    assert _said(root, "page.turn.review.check") == [
        copy.text("page.turn.review.check", state="Active", **names)
    ]


def _aside_order(root: El) -> list[str]:
    """The groups of the left rail, in page order."""
    (aside,) = root.all(lambda e: e.tag == "aside")
    marks = ("data-work", "data-tree-yours", "data-tree-source")
    return [
        m
        for e in aside.all(lambda e: any(k in e.attrs for k in marks))
        for m in marks
        if m in e.attrs
    ]


def test_after_the_commit_your_work_says_the_files_are_saved_on_the_branch(guide: Guide) -> None:
    """T2: "No file is changed" made personas think that the work was lost."""
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    root = guide.get("/guide/add/push")
    (work,) = root.all(has("data-work"))
    keys = [e.attrs["data-copy"] for e in work.all(has("data-copy"))]
    assert "frame.work.none" not in keys
    assert "frame.work.none.saved" in keys
    # The list of the files sits right under Your work, and the two agree.
    assert _aside_order(root) == ["data-work", "data-tree-yours", "data-tree-source"]
    assert _yours(root) == {p: [] for p in sorted(paths)}
    note = copy.text("frame.tree.yours.note", default="main")
    assert "does not have" not in note
    assert "on your branch" in note
    # A clean branch with nothing of its own still says "No file is changed".
    _accepted(guide, _branch(guide))
    root = guide.get("/guide/add/review")
    (work,) = root.all(has("data-work"))
    keys = [e.attrs["data-copy"] for e in work.all(has("data-copy"))]
    assert "frame.work.none" in keys
    assert "frame.work.none.saved" not in keys


def test_commit_page_shows_the_author_that_git_will_use(guide: Guide) -> None:
    _ready_for_turn(guide)
    root = guide.get("/guide/add/commit")
    assert _said(root, "page.turn.commit.author") == [
        copy.text("page.turn.commit.author", name="Dana Lee", email="dana@example.com")
    ]
    assert _said(root, "page.turn.commit.no_author") == []
    assert not [c for c in _commands(root) if c.startswith("git config")]
    # The old line that frightened a junior is gone.
    assert "page.turn.commit.fail" not in copy.COPY


def test_commit_page_without_an_author_gives_the_two_config_commands(
    guide: Guide, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    _ready_for_turn(guide)
    _git(guide.project, "config", "--unset", "user.email")
    root = guide.get("/guide/add/commit")
    assert _said(root, "page.turn.commit.author") == []
    assert _said(root, "page.turn.commit.no_author") == [copy.text("page.turn.commit.no_author")]
    configs = [c for c in _commands(root) if c.startswith("git config")]
    assert configs == list(CONFIG_COMMANDS)
    assert _said(root, "page.turn.commit.config.name") == [
        copy.text("page.turn.commit.config.name")
    ]
    assert _said(root, "page.turn.commit.config.email") == [
        copy.text("page.turn.commit.config.email")
    ]
    # The tool only reads the settings: it sets nothing.
    assert _out(guide.project, "config", "--get", "user.name") == "Dana Lee"
    used = {c[2] for c in guide.runner.calls if c[:2] == ("git", "config")}
    assert used <= {"--get", "--get-all"}, used


def test_look_page_says_how_to_open_a_terminal(guide: Guide) -> None:
    _ready_for_turn(guide)
    root = guide.get("/guide/add/look")
    for key in ("page.turn.look.terminal.mac", "page.turn.look.terminal.windows"):
        assert _said(root, key) == [copy.text(key)], key
    assert "Terminal" in copy.text("page.turn.look.terminal.mac")
    assert "Git Bash" in copy.text("page.turn.look.terminal.windows")
    assert "moves the terminal to the folder of the project" in copy.text("page.turn.cd")


def test_dashboards_page_says_a_new_table_is_on_no_dashboard_yet(guide: Guide) -> None:
    _said_open(guide)
    _prod_schema(guide, "analytics")
    root = guide.get("/guide/add/dashboards")
    assert "dashboards show your changes" not in copy.text("page.turn.dashboards.step.3")
    assert _said(root, "page.turn.dashboards.new_table") == [
        copy.text("page.turn.dashboards.new_table")
    ]
    assert "dashboard" in copy.text("page.turn.dashboards.new_table")


REUSE = (
    "WITH o AS (SELECT customer_id, ordered_at FROM shop.orders), "
    "i AS (SELECT order_id, qty FROM shop.order_items)\n"
    "SELECT o.customer_id, max(o.ordered_at) AS last_at, (SELECT sum(qty) FROM i) AS q "
    "FROM o GROUP BY o.customer_id\n"
)


def test_summary_names_the_reuse_its_caution_the_sources_file_and_the_key_test(
    guide: Guide,
) -> None:
    _start(
        guide,
        REUSE,
        {
            "assemble.reuse.weekly.shop.orders": "accept:stg_shop__orders",
            "assemble.key.weekly": "key_yes:customer_id",
        },
    )
    change = _work(guide).session.current()  # type: ignore[union-attr]
    (model,) = change.models
    _write_all(guide)
    _build(guide)
    lines = _summary(guide)
    caution = (
        "weekly reads ordered_at from stg_shop__orders, which computes ordered_at as "
        "`CAST(ordered_at AS DATE)`. The pasted SQL reads ordered_at as it is in shop.orders."
    )
    assert lines == [
        copy.text("add.summary.model", model=model.name, folder="models/marts/marketing"),
        copy.text("add.summary.sources", path="models/staging/shop/sources.yml"),
        copy.text(
            "add.summary.sources.team",
            source="shop",
            files="models/staging/shop/_shop__sources.yml",
        ),
        copy.text("add.summary.reuse", model=model.name, team="stg_shop__orders"),
        copy.text("add.summary.reuse.caution", caution=caution),
        copy.text("add.summary.key_test", model=model.name, columns="customer_id"),
        copy.text("add.summary.built", built="5", passed="8"),
    ]


def test_summary_names_the_key_test_file_of_a_key_of_two_columns(guide: Guide) -> None:
    _start(guide, TWO_KEYS, {"assemble.key.weekly": "key_yes:a_code,b_code"})
    change = _work(guide).session.current()  # type: ignore[union-attr]
    (key_test,) = change.singular_tests
    paths = _write_all(guide)
    assert key_test.path in paths
    _build(guide)
    lines = _summary(guide)
    line = copy.text(
        "add.summary.key_test.file",
        model=key_test.model,
        columns="a_code and b_code",
        path=key_test.path,
    )
    assert line in lines
    # No reuse and no sources file in this work: no line for them.
    assert not [x for x in lines if "team model" in x or "sources file" in x]


def test_the_commit_term_is_true_before_and_after_the_push() -> None:
    from dbtw.core.teach import GUIDE_TERMS

    (commit,) = [term for term in GUIDE_TERMS if term.name == "commit"]
    assert "Nobody on your team sees it yet" not in commit.plain
    assert "until you send it" in commit.plain


# ---------------------------------------------------------------- persona round 4
#
# U1: the note "on the git site" shows only for a branch with commits that the
# default branch lacks, on origin. U3: the header after the push claims no
# pull request and no wait. U8: "Only on your branch" lists only committed
# files. U7: what to do when a check fails or a reviewer asks for a change.
# U6: the summary names the model of each key line, and a CAUTION as a plain
# sentence.

_PUSHED_NOTES = ("frame.work.pushed", "frame.work.pushed.folder")


def test_the_default_branch_with_no_change_claims_no_push(guide: Guide) -> None:
    """U1: main is at origin/main, but main has nothing that main lacks."""
    for url in ("/guide/setup", "/guide/"):
        root = guide.get(url)
        assert pill(root) == copy.text("frame.branch.clean", branch="main"), url
        assert _work_notes(root) == [], url
        (work,) = root.all(has("data-work"))
        keys = [e.attrs["data-copy"] for e in work.all(has("data-copy"))]
        assert keys == ["frame.work.none"], url


def test_a_pushed_branch_that_main_has_claims_no_push(guide: Guide) -> None:
    """U1: after the team accepts the branch, nothing of it waits on the git site."""
    branch = _pushed(guide)
    assert _work_notes(guide.get("/guide/add/review")) == ["frame.work.pushed.folder"]
    _accepted(guide, branch)
    root = guide.get("/guide/add/review")
    assert pill(root) == copy.text("frame.branch.same", branch=branch, default="main")
    assert _work_notes(root) == []
    # A new branch from main, pushed with no commit of its own.
    _git(guide.project, "switch", "-q", "-c", "empty", "origin/main")
    _git(guide.project, "push", "-q", "-u", "origin", "empty")
    root = guide.get("/guide/")
    assert pill(root) == copy.text("frame.branch.same", branch="empty", default="main")
    assert _work_notes(root) == []


def test_header_after_the_push_says_only_what_git_shows(guide: Guide) -> None:
    """U3: the tool cannot see a pull request, so the header claims none."""
    branch = _pushed(guide)
    pushed = copy.text("frame.branch.pushed.folder", branch=branch, default="main")
    assert pill(guide.get("/guide/add/review")) == pushed
    _git(guide.project, "remote", "set-url", "origin", GITHUB)
    root = guide.get("/guide/add/review")
    said = copy.text("frame.branch.pushed", branch=branch, default="main")
    assert pill(root) == said
    for key in ("frame.branch.pushed", "frame.branch.pushed.folder"):
        words = copy.text(key, branch="b", default="main")
        assert "wait" not in words and "team" not in words and "review" not in words, key
        assert "not in main" in words, key
    # The review page does not say that the header confirms the pull request.
    assert "page.turn.review.wait" not in copy.COPY
    assert said not in squash(page_body(root).text())
    # The check on the git site stays the one way to confirm it.
    assert _said(root, "page.turn.review.check") == [
        copy.text("page.turn.review.check", state="Open", branch=branch, default="main")
    ]


def test_only_on_your_branch_lists_only_committed_files(guide: Guide) -> None:
    """U8: a file that git does not track yet, or has not committed, is on no branch."""
    paths = _ready_for_turn(guide)
    root = guide.get("/guide/add/commit")
    assert _yours(root) == {}
    assert _work_notes(root) == ["frame.work.note"]
    _commit_written(guide, paths)
    assert _yours(guide.get("/guide/add/push")) == {p: [] for p in sorted(paths)}
    # After the commit: a change to a committed file keeps its mark, and a new
    # file is in Your work only.
    changed = sorted(paths)[0]
    (guide.project / changed).write_text("-- changed\n", encoding="utf-8")
    (guide.project / "models" / "extra.sql").write_text("select 1\n", encoding="utf-8")
    root = guide.get("/guide/")
    assert _yours(root) == {p: (["changed"] if p == changed else []) for p in sorted(paths)}
    (work,) = root.all(has("data-work"))
    assert "models/extra.sql" in squash(work.text())


def test_dashboards_page_says_what_to_do_when_a_change_is_asked(guide: Guide) -> None:
    """U7: change the file, build again, commit and push to the same branch."""
    _said_open(guide)
    root = guide.get("/guide/add/dashboards")
    assert _said(root, "page.turn.dashboards.change.lead") == [
        copy.text("page.turn.dashboards.change.lead")
    ]
    steps = [_said(root, f"page.turn.dashboards.change.step.{n}") for n in (1, 2, 3, 4)]
    assert steps == [[copy.text(f"page.turn.dashboards.change.step.{n}")] for n in (1, 2, 3, 4)]
    assert _said(root, "page.turn.dashboards.change.same") == [
        copy.text("page.turn.dashboards.change.same")
    ]
    # Build again in the guide, then commit: the first command is `cd`, then git.
    folder = "cd " + shlex.quote(str(guide.project.resolve()))
    assert [c.split()[0] for c in _commands(root)] == [folder.split()[0], "git", "git", "git"]
    assert _commands(root)[0] == folder
    assert "new pull request" in copy.text("page.turn.dashboards.change.same")


def test_dashboards_page_says_that_the_reader_can_connect_the_dashboard(guide: Guide) -> None:
    """U7: the reader can be the person who connects the dashboard."""
    _said_open(guide)
    _prod_schema(guide, "analytics")
    root = guide.get("/guide/add/dashboards")
    assert _said(root, "page.turn.dashboards.new_table") == [
        copy.text("page.turn.dashboards.new_table")
    ]
    assert "you or a person on your team" in copy.text("page.turn.dashboards.new_table")


def test_count_words_follow_the_count() -> None:
    """U11: "1 tests passed". Each counted noun has a text for one."""
    assert copy.count_key("run.summary.ok", 1) == "run.summary.ok.one"
    assert copy.count_key("run.summary.ok", 0) == "run.summary.ok"
    assert copy.count_key("run.summary.ok", 2) == "run.summary.ok"
    assert copy.text("run.summary.ok.one", built="3") == "Done. 3 built, 1 test passed."
    assert copy.text("add.summary.built.one", built="3").endswith("3 built, 1 test passed.")
    assert copy.text("run.failures.one") == "1 row failed this check."
    assert copy.text("setup.ok.5.one") == "dbt read 1 model."
    assert copy.text("frame.branch.work.one", branch="b") == "on b · 1 file not saved in git"
    for key in copy.COPY:
        if key.endswith(".one"):
            assert key.removesuffix(".one") in copy.COPY, key
            assert copy.COPY[key] != copy.COPY[key.removesuffix(".one")], key


def test_summary_names_the_model_of_each_key_line(guide: Guide) -> None:
    """U6: "Adds the key test" and then "No key test" read as one model."""
    _clean(guide)
    lines = _write_build_and_summary(guide)
    unknown = copy.text("add.summary.key_unknown", model="stg_shop__payments")
    assert unknown in lines
    assert unknown.startswith("No key test for stg_shop__payments:")
    assert "the key is not known" in unknown
    # The key lines stand together, before the build line.
    test = copy.text("add.summary.key_test", model="weekly", columns="customer_id")
    assert lines.index(unknown) == lines.index(test) + 1
    assert lines[-1] == copy.text("add.summary.built", built="5", passed="8")


def test_summary_says_a_caution_as_a_plain_sentence(guide: Guide) -> None:
    """U6: no raw "CAUTION:" label in the text that a reviewer reads."""
    _start(
        guide,
        REUSE,
        {
            "assemble.reuse.weekly.shop.orders": "accept:stg_shop__orders",
            "assemble.key.weekly": "key_yes:customer_id",
        },
    )
    lines = _write_build_and_summary(guide)
    assert not [line for line in lines if "CAUTION" in line]
    said = (
        "weekly reads ordered_at from stg_shop__orders, which computes ordered_at as "
        "`CAST(ordered_at AS DATE)`. The pasted SQL reads ordered_at as it is in shop.orders."
    )
    line = copy.text("add.summary.reuse.caution", caution=said)
    assert line in lines
    assert line.startswith("Check this difference: weekly reads ordered_at")


def _write_build_and_summary(guide: Guide) -> list[str]:
    _write_all(guide)
    _build(guide)
    return _summary(guide)


def test_summary_counts_one_test_in_the_singular(guide: Guide) -> None:
    """U11: the build line of the summary says "1 test passed"."""

    def one_test(results: dict[str, object]) -> None:
        nodes = results["results"]
        assert isinstance(nodes, list)
        tests = [r for r in nodes if str(r["unique_id"]).startswith("test.")]
        results["results"] = [r for r in nodes if r not in tests[1:]]

    _clean(guide)
    guide.runner.build_edit = one_test
    lines = _write_build_and_summary(guide)
    assert lines[-1] == copy.text("add.summary.built.one", built="5")
    assert lines[-1].endswith("5 built, 1 test passed.")


# ---------------------------------------------------------------- persona round 5
#
# V2: page 41 showed the absolute path of the dbt of the tool and `--defer
# --state` with no word on them. V3: it offered the seed and the clean copy to
# a dashboard, and called a view a table. V4: the summary kept "Your step
# reads ordered_at" after the reuse removed the step, and the SQL did not read
# the column. V7: the password hint on an SSH push URL.


def _turn_keys(root: El) -> list[str]:
    """The copy keys of the page body after the counter and the title, in order."""
    keys = [e.attrs["data-copy"] for e in page_body(root).all(has("data-copy"))]
    return keys[keys.index("page.turn.dashboards.title") + 1 :]


def test_dashboards_page_sends_a_change_to_build_now_in_the_guide(guide: Guide) -> None:
    """W16 builds a file that the person changed, so step 2 of a change opens
    Build now in the guide. The page gives no build command to type.

    Persona round 7 (Y3): the step gave two ways (a link and "Open step k"),
    and "opens step k in place of this page" frightened a junior. The step
    keeps one way, the link, and says how to come back."""
    _said_open(guide)
    root = guide.get(DASHBOARDS)
    (steps,) = page_body(root).all(has("data-change-steps"))
    (link,) = steps.all(lambda e: e.tag == "a" and e.attrs.get("data-link") == "build")
    assert link.attrs["href"] == BUILD
    assert squash(link.text()) == copy.text("page.build.title")
    assert _said(root, "page.turn.dashboards.change.step.2") == [
        "Click Build now. The guide builds your changed files and shows the new rows."
    ]
    assert _said(root, "page.turn.dashboards.change.build") == [
        "After the build, come back to this page from the list on the left."
    ]
    text = squash(page_body(root).text())
    assert "Open step" not in text
    assert "in place of this page" not in text
    assert "dbt build" not in text
    assert "--defer" not in text
    assert not [c for c in _commands(root) if c.startswith("dbt")]
    # The guide runs no dbt to show the page.
    builds = len(_builds(guide))
    guide.get(DASHBOARDS)
    assert len(_builds(guide)) == builds


def _rail_link(root: El, page: str) -> str | None:
    """The href of the rail step of the your-turn page `page`, or None with no link."""
    for step in root.all(has("data-step")):
        if step.all(has("data-copy"))[0].attrs["data-copy"] == f"page.turn.{page}.title":
            links = step.all(lambda e: e.tag == "a")
            return links[0].attrs["href"] if links else None
    raise AssertionError(page)


def test_a_change_after_the_pull_request_goes_to_build_now_and_back(guide: Guide) -> None:
    """A changed file opens Build now in place of page 41 until the new build
    passes. Then page 41 opens again, and the person still said that the pull
    request is open. A person who changed nothing opens page 41 at once.

    Page 41 says "After the build, come back to this page from the list on
    the left" (persona round 7, Y3): after the build passes, the rail on the
    build page links to page 41. Before, the rail has no link to it."""
    _said_open(guide)
    assert guide.client.get(DASHBOARDS).status_code == 200
    weekly = guide.project / "models/marts/marketing/weekly.sql"
    weekly.write_text(weekly.read_text(encoding="utf-8") + "-- my change\n", encoding="utf-8")
    assert _goes_to(guide, DASHBOARDS) == BUILD
    assert _goes_to(guide, "/guide/add/commit") == BUILD
    assert _rail_link(guide.get(BUILD), "dashboards") is None
    _build(guide)
    root = guide.get(BUILD)
    assert _rail_link(root, "dashboards") == DASHBOARDS
    assert _rail(root)["dashboards"] == "done"
    # The changed file is not committed: the rail says so on the commit step.
    assert _rail(root)["commit"] == "todo"
    assert _rail_link(root, "commit") == "/guide/add/commit"
    assert guide.client.get(DASHBOARDS).status_code == 200
    assert _work(guide).pr_open is True
    root = guide.get(DASHBOARDS)
    assert [c.split()[1] for c in _commands(root)[1:]] == ["add", "commit", "push"]


def test_the_rail_has_no_link_to_a_later_page_before_the_pull_request(guide: Guide) -> None:
    """Before the person says that the pull request is open, a later step of
    the rail stays locked, also when the guide can open it."""
    _ready_for_turn(guide)
    root = guide.get(BUILD)
    assert _rail_link(root, "look") is None
    assert _rail(root)["look"] == "locked"


def test_dashboards_page_says_first_when_the_part_of_the_person_is_done(guide: Guide) -> None:
    _said_open(guide)
    root = guide.get("/guide/add/dashboards")
    assert _turn_keys(root)[0] == "page.turn.dashboards.done"
    (done,) = page_body(root).all(has("data-copy", "page.turn.dashboards.done"))
    assert squash(done.text()) == copy.text("page.turn.dashboards.done")


def test_dashboards_page_names_only_the_end_tables_of_the_work(guide: Guide) -> None:
    """The clean copy stg_shop__payments is not for a dashboard: weekly reads it.
    The SELECT of weekly takes the default of its folder, 'table' (issue #74):
    dbt makes a table."""
    _said_open(guide)
    _prod_schema(guide, "analytics")
    root = guide.get("/guide/add/dashboards")
    where = copy.text(
        "page.turn.dashboards.where.table",
        folder="models/marts/marketing",
        relation="guide_shop.analytics",
        name="weekly",
    )
    assert _said(root, "page.turn.dashboards.where.table") == [where]
    assert _said(root, "page.turn.dashboards.where.view") == []
    # No line of the page outside the build command names the clean copy.
    (steps,) = page_body(root).all(has("data-change-steps"))
    rest = squash(page_body(root).text()).replace(squash(steps.text()), "")
    assert "stg_shop__payments" not in rest
    assert "weekly" in rest
    assert _said(root, "page.turn.dashboards.new_table") == [
        copy.text("page.turn.dashboards.new_table")
    ]
    assert "table weekly" in where


# A CREATE TABLE in the end folder, whose default is 'table': the file has no
# materialized config, and dbt makes a table from the folder default.
TABLE_END = (
    "CREATE TABLE weekly AS SELECT customer_id, count(*) AS n FROM stg_shop__orders GROUP BY 1"
)


def _table_end(guide: Guide) -> None:
    _start(guide, TABLE_END, {"assemble.key.weekly": "key_yes:customer_id"})
    (model,) = _work(guide).session.current().models  # type: ignore[union-attr]
    assert model.materialization is None
    _write_all(guide)
    _build(guide)
    _say_open(guide)


def test_dashboards_page_calls_an_end_table_from_the_folder_default_a_table(
    guide: Guide,
) -> None:
    _table_end(guide)
    _prod_schema(guide, "analytics")
    root = guide.get("/guide/add/dashboards")
    assert _said(root, "page.turn.dashboards.where.table") == [
        copy.text(
            "page.turn.dashboards.where.table",
            folder="models/marts/marketing",
            relation="guide_shop.analytics",
            name="weekly",
        )
    ]
    assert _said(root, "page.turn.dashboards.where.view") == []


def test_dashboards_page_without_a_production_folder_names_the_kind(guide: Guide) -> None:
    _table_end(guide)
    _prod_schema(guide, "analytics", drop="models/marts/marketing")
    root = guide.get("/guide/add/dashboards")
    assert _said(root, "page.turn.dashboards.where.unknown.table") == [
        copy.text(
            "page.turn.dashboards.where.unknown.table",
            folder="models/marts/marketing",
            name="weekly",
        )
    ]
    assert _said(root, "page.turn.dashboards.where.table") == []


# The step o returns ordered_at, and the model does not read it.
REUSE_UNREAD = (
    "WITH o AS (SELECT customer_id, ordered_at FROM shop.orders), "
    "i AS (SELECT order_id, qty FROM shop.order_items)\n"
    "SELECT o.customer_id, count(*) AS n, (SELECT sum(qty) FROM i) AS q "
    "FROM o GROUP BY o.customer_id\n"
)
_ACCEPT_REUSE = {
    "assemble.reuse.weekly.shop.orders": "accept:stg_shop__orders",
    "assemble.key.weekly": "key_yes:customer_id",
}


def test_summary_drops_the_difference_of_a_column_that_the_model_does_not_read(
    guide: Guide,
) -> None:
    _start(guide, REUSE_UNREAD, _ACCEPT_REUSE)
    card = next(
        d
        for d in _work(guide).session.current().decisions  # type: ignore[union-attr]
        if d.key == "assemble.reuse.weekly.shop.orders"
    )
    # The card still says the difference: the person has not answered yet.
    assert "ordered_at" in card.reason
    lines = _write_build_and_summary(guide)
    assert copy.text("add.summary.reuse", model="weekly", team="stg_shop__orders") in lines
    assert not [line for line in lines if "ordered_at" in line]
    assert not [line for line in lines if "Your step" in line or "your step" in line]


def test_summary_says_a_difference_that_the_model_reads_as_a_fact_of_the_model(
    guide: Guide,
) -> None:
    _start(guide, REUSE, _ACCEPT_REUSE)
    lines = _write_build_and_summary(guide)
    fact = (
        "weekly reads ordered_at from stg_shop__orders, which computes ordered_at as "
        "`CAST(ordered_at AS DATE)`. The pasted SQL reads ordered_at as it is in shop.orders."
    )
    assert copy.text("add.summary.reuse.caution", caution=fact) in lines
    assert not [line for line in lines if "Your step" in line or "your step" in line]


def test_push_page_gives_the_password_hint_only_for_an_https_push_url(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    folder = _folder_origin(guide)
    _split_origin(guide, folder, "https://github.com/acme/shop.git")
    root = guide.get("/guide/add/push")
    assert _said(root, "page.turn.push.fail") == [copy.text("page.turn.push.fail")]
    assert _said(root, "page.turn.push.fail.key") == []
    assert "password" in copy.text("page.turn.push.fail")
    for push in (GITHUB, "ssh://git@github.com/acme/shop.git", folder):
        _split_origin(guide, folder, push)
        root = guide.get("/guide/add/push")
        assert _said(root, "page.turn.push.fail") == [], push
        assert _said(root, "page.turn.push.fail.key") == [copy.text("page.turn.push.fail.key")]
    assert "password" not in copy.text("page.turn.push.fail.key")
    assert "Permission denied" in copy.text("page.turn.push.fail.key")


def test_commit_and_push_pages_say_the_check_once(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    root = guide.get("/guide/add/commit")
    assert len(_said(root, "page.turn.commit.check")) == 1
    assert squash(page_body(root).text()).count("Check:") == 1
    _commit_written(guide, paths)
    root = guide.get("/guide/add/push")
    assert len(_said(root, "page.turn.push.check")) == 1
    assert squash(page_body(root).text()).count("Check:") == 1


def test_after_the_commit_the_side_box_names_the_list_in_a_full_sentence(guide: Guide) -> None:
    """V8: "Only on your branch lists them." read as a broken sentence."""
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    said = copy.text("frame.work.none.saved")
    assert "Only on your branch lists them" not in said
    assert 'The list "Only on your branch"' in said
    # The team list shows on the commit page after the commit too.
    root = guide.get("/guide/add/commit")
    assert _texts(root, "page.turn.commit.done") == [copy.text("page.turn.commit.done")]
    assert _aside_order(root) == ["data-work", "data-tree-yours", "data-tree-source"]
    assert _tree_names(root)


def test_an_end_model_with_no_materialization_is_a_view_and_an_ephemeral_one_is_not_listed() -> (
    None
):
    """dbt makes a view when no config and no folder default sets one. The
    folders of guide_shop all set one, so this reads the map of the guide."""
    from dbtw.web.guide_add import _OBJECT

    assert _OBJECT.get(None) == "view"
    assert _OBJECT.get("incremental") == "table"
    assert _OBJECT.get("ephemeral") is None


# ---------------------------------------------------------------- persona round 6
#
# X1: page 41 said "Change the file" and "Commit your files, and push them
# again" with no commands. X2: page 40 let the person go on with no word that
# the pull request is open, and page 41 then said "done when your pull request
# is open". X8: the push page did not say what `-u` does.

REVIEW = "/guide/add/review"
DASHBOARDS = "/guide/add/dashboards"


def _said_open(guide: Guide) -> str:
    """The work of `_pushed`, and the person says that the pull request is open."""
    branch = _pushed(guide)
    guide.get(REVIEW)
    assert _post(guide, REVIEW, {}) == DASHBOARDS
    return branch


def _say_open(guide: Guide) -> str:
    """Commit and push the written files of the work, then say that the pull request is open."""
    _commit_written(guide, list(_work(guide).written))
    branch = _branch(guide)
    _git(guide.project, "push", "-q", "-u", "origin", branch)
    assert _post(guide, REVIEW, {}) == DASHBOARDS
    return branch


def _blocks_of(root: El) -> list[tuple[str, list[str]]]:
    """Each command block of the page: the command and the copy keys of its line."""
    blocks = []
    for block in page_body(root).all(has("data-command")):
        (pre,) = block.all(lambda e: e.tag == "pre")
        keys = [
            e.attrs["data-copy"] for e in block.all(lambda e: e.tag == "p")[0].all(has("data-copy"))
        ]
        blocks.append((pre.text(), keys))
    return blocks


def test_review_page_locks_next_until_the_person_says_the_pull_request_is_open(
    guide: Guide,
) -> None:
    _pushed(guide)
    root = guide.get(REVIEW)
    # One action, one primary button: Next is plain and has no link.
    assert "href" not in _next(root).attrs
    assert "primary" not in _next(root).attrs.get("class", "").split()
    (button,) = _primaries(root)
    assert squash(button.text()) == copy.text("page.turn.review.action")
    assert button.tag == "button"
    (form,) = page_body(root).all(lambda e: e.tag == "form")
    assert form.attrs["action"] == REVIEW
    assert form.attrs["method"] == "post"
    assert _texts(root, "page.turn.review.next_locked") == [
        copy.text("page.turn.review.next_locked")
    ]
    # The check of what the git site shows stays on the page.
    assert len(_said(root, "page.turn.review.check")) == 1
    # The dashboards page does not open by its address either.
    assert _goes_to(guide, DASHBOARDS) == REVIEW
    assert _work(guide).pr_open is False
    assert _post(guide, REVIEW, {}) == DASHBOARDS
    assert _work(guide).pr_open is True
    root = guide.get(REVIEW)
    assert _next(root).attrs.get("href") == DASHBOARDS
    assert [e.attrs.get("data-link") for e in _primaries(root)] == ["next"]
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _said(root, "page.turn.review.said") == [copy.text("page.turn.review.said")]
    assert _texts(root, "page.turn.review.next_locked") == []
    guide.get(DASHBOARDS)


def test_review_page_refuses_the_answer_before_git_shows_the_push(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    html = _post(guide, REVIEW, {}, status=200)
    # Said one time, at the top of the page (issue #71).
    said = squash(page_body(parse(html)).text())
    assert said.count(copy.text("page.turn.review.not_pushed")) == 1
    assert _work(guide).pr_open is False
    assert _goes_to(guide, DASHBOARDS) == REVIEW


def test_dashboards_page_and_side_box_say_only_what_the_person_said(guide: Guide) -> None:
    branch = _said_open(guide)
    root = guide.get(DASHBOARDS)
    (done,) = page_body(root).all(has("data-copy", "page.turn.dashboards.done"))
    said = copy.text("page.turn.dashboards.done")
    assert squash(done.text()) == said
    assert said.startswith("You said that your pull request is open.")
    (work,) = root.all(has("data-work"))
    keys = [e.attrs["data-copy"] for e in work.all(has("data-copy"))]
    assert "frame.work.said_open" in keys
    assert copy.text("frame.work.said_open") == "You said that your pull request is open."
    # The side box says it on each page of the work branch, and not on another branch.
    _git(guide.project, "switch", "-q", "main")
    (work,) = guide.get("/guide/").all(has("data-work"))
    assert "frame.work.said_open" not in [e.attrs["data-copy"] for e in work.all(has("data-copy"))]
    _git(guide.project, "switch", "-q", branch)
    # A new paste ends the work, and the answer with it.
    _paste(guide, CLEAN, "daily")
    assert _work(guide).pr_open is False
    (work,) = guide.get("/guide/").all(has("data-work"))
    assert "frame.work.said_open" not in [e.attrs["data-copy"] for e in work.all(has("data-copy"))]


def test_dashboards_page_gives_each_command_of_a_change(guide: Guide) -> None:
    branch = _said_open(guide)
    paths = list(_work(guide).written)
    root = guide.get(DASHBOARDS)
    (steps,) = page_body(root).all(has("data-change-steps"))
    # Step 1: the files of the work, and what opens them.
    listed = [e.text() for e in steps.all(has("data-project", "path"))]
    assert listed == paths
    assert _said(root, "page.turn.dashboards.change.step.1") == [
        copy.text("page.turn.dashboards.change.step.1")
    ]
    assert "a text editor or the editor of your team" in copy.text(
        "page.turn.dashboards.change.step.1"
    )
    # Steps 3 and 4: each command, with its one line. Step 2 is Build now in the guide.
    message = copy.text("add.change_message", models="stg_shop__payments, weekly")
    assert _blocks_of(root) == [
        ("cd " + shlex.quote(str(guide.project.resolve())), ["page.turn.cd"]),
        ("git add -- " + " ".join(paths), ["page.turn.dashboards.change.add"]),
        ("git commit -m " + shlex.quote(message), ["page.turn.dashboards.change.commit"]),
        ("git push", ["page.turn.dashboards.change.push"]),
    ]
    assert '"modified"' in copy.text("page.turn.dashboards.change.add")
    assert "-u" in copy.text("page.turn.dashboards.change.push")
    # The same Check lines as the commit page and the push page.
    assert _said(root, "page.turn.commit.check") == [
        copy.text("page.turn.commit.check", pill=copy.text("frame.branch.saved", branch=branch))
    ]
    pushed = copy.text("frame.branch.pushed.folder", branch=branch, default="main")
    note = copy.text("frame.work.pushed.folder")
    assert _said(root, "page.turn.push.check") == [
        copy.text("page.turn.push.check", pill=pushed, note=note)
    ]


def test_the_change_commands_of_the_dashboards_page_put_a_change_on_the_branch(
    guide: Guide,
) -> None:
    """The person changes a file and types the add, commit and push commands
    of page 41 in a shell: the new commit is on the branch of origin."""
    branch = _said_open(guide)
    root = guide.get(DASHBOARDS)
    commands = [text for text, _keys in _blocks_of(root)]
    git_lines = [c for c in commands if c.startswith("git ")]
    assert [c.split()[1] for c in git_lines] == ["add", "commit", "push"]
    changed = _work(guide).written[-1]
    with (guide.project / changed).open("a", encoding="utf-8") as handle:
        handle.write("\n# changed after the review\n")
    status = _out(guide.project, "status", "--short", "--", changed)
    assert status == f"M {changed}"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    before = _out(guide.project, "rev-parse", "HEAD")
    for command in git_lines:
        subprocess.run(
            command, shell=True, cwd=guide.project, env=env, check=True, capture_output=True
        )
    head = _out(guide.project, "rev-parse", "HEAD")
    assert head != before
    assert _out(guide.project, "rev-parse", f"origin/{branch}") == head
    remote = _out(guide.project, "ls-remote", "origin", f"refs/heads/{branch}").split()[0]
    assert remote == head
    assert _out(guide.project, "show", "--name-only", "--format=", "HEAD") == changed
    # The header follows git: the new commit is on the git site.
    root = guide.get("/guide/")
    assert pill(root) == copy.text("frame.branch.pushed.folder", branch=branch, default="main")


def test_push_page_says_what_minus_u_does(guide: Guide) -> None:
    paths = _ready_for_turn(guide)
    _commit_written(guide, paths)
    root = guide.get("/guide/add/push")
    said = copy.text("page.turn.push.upstream")
    assert _said(root, "page.turn.push.upstream") == [said]
    assert "-u" in said and "git push" in said
    # Said once, after the push command and before the check.
    keys = [e.attrs["data-copy"] for e in page_body(root).all(has("data-copy"))]
    assert keys.index("page.turn.push.push") < keys.index("page.turn.push.upstream")
    assert keys.index("page.turn.push.upstream") < keys.index("page.turn.push.check")


# X5: page 26 names the team file _shop__sources.yml, and the side box listed
# only .sql and .csv files.

TEAM_YML = {
    "models/marts/marketing/": ["_marketing.yml", "exposures.yml"],
    "models/staging/shop/": ["_shop__models.yml", "_shop__sources.yml"],
    "seeds/": ["_seeds.yml"],
}


def _tree_by_folder(root: El) -> dict[str, list[str]]:
    (tree,) = [t for t in root.all(has("class", "tree")) if "data-tree-yours" not in t.attrs]
    folders: dict[str, list[str]] = {}
    current = ""
    for row in (c for c in tree.children if isinstance(c, El)):
        name = squash(row.text(skip=has("data-tag")))
        if row.attrs.get("class", "").split(" ")[0] == "folder":
            current = name
            folders[current] = []
        else:
            folders[current].append(name)
    return folders


def test_side_box_lists_the_yml_files_of_the_team(guide: Guide) -> None:
    _clean(guide)
    sources = guide_files.preview_files(_work(guide))[0]
    assert sources.kind == "sources"
    root = guide.get(_url("file_sources", 0))
    # The page names the team file, and the side box lists it.
    assert "_shop__sources.yml" in squash(page_body(root).text())
    folders = _tree_by_folder(root)
    for folder, names in TEAM_YML.items():
        assert [n for n in folders[folder] if n.endswith(".yml")] == names, folder
    assert folders["models/staging/shop/"] == [
        "stg_shop__customers.sql",
        "stg_shop__orders.sql",
        "_shop__models.yml",
        "_shop__sources.yml",
    ]
    # After the write, the new sources file of the tool is not in the team list.
    _write_all(guide)
    root = guide.get("/guide/")
    assert "sources.yml" not in _tree_by_folder(root)["models/staging/shop/"]


def test_tree_takes_the_yml_files_from_the_default_branch_or_from_the_disk(guide: Guide) -> None:
    project_map = _state(guide).project_map
    assert project_map is not None
    every = {node.path for node in project_map.nodes.values() if node.path}
    team_yml = "models/staging/shop/_shop__sources.yml"
    # A .yml file that main lacks is not in the tree.
    team = Team(
        "main", frozenset(every | {"models/staging/shop/_shop__models.yml"}), 0, frozenset()
    )
    lines, _yours = _tree(project_map, (), (), team)
    names = [name for kind, name, _lit, _change in lines if kind == "file"]
    assert "_shop__models.yml" in names
    assert "_shop__sources.yml" not in names
    # A .yml file in a folder below a folder of the map is not a file of that folder.
    deep = Team("main", frozenset(every | {"models/staging/shop/more/x.yml"}), 0, frozenset())
    lines, _yours = _tree(project_map, (), (), deep)
    assert "x.yml" not in [name for _kind, name, _lit, _change in lines]
    # Without a default branch, the tree shows the .yml files on disk, with the mark of git.
    (guide.project / team_yml).write_text("version: 2\n", encoding="utf-8")
    changes = (Change(team_yml, "changed"),)
    lines, _yours = _tree(project_map, changes, (), None)
    rows = {name: change for kind, name, _lit, change in lines if kind == "file"}
    assert rows["_shop__sources.yml"] == "changed"
    assert rows["_shop__models.yml"] is None
    assert "README.md" not in rows


# X6: the words of the area page became the description of the end model
# (page 32) with no notice.


def test_area_page_says_that_the_words_become_the_description_of_the_model(guide: Guide) -> None:
    _paste(guide, CLEAN, "weekly")
    root = guide.get("/guide/add/area_pick")
    said = copy.text("page.area_pick.subject.note")
    assert _texts(root, "page.area_pick.subject.note") == [said]
    assert "description" in said and ".yml file" in said and "team" in said
    # The note sits under the box of the words, in the form.
    (form,) = page_body(root).all(lambda e: e.tag == "form")
    assert form.all(has("data-copy", "page.area_pick.subject.note"))
    # The words are the description of the end model in its .yml file.
    _pick_if_offered(guide, "models/marts/marketing", "Weekly totals by customer")
    _post(guide, BRANCH, {})
    _answer_the_rest(_work(guide).session)  # type: ignore[arg-type]
    files = guide_files.preview_files(_work(guide))
    (schema,) = [f for f in files if f.path == "models/marts/marketing/weekly.yml"]
    assert "description: Weekly totals by customer" in schema.content
