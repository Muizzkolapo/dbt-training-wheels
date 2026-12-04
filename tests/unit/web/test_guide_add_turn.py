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
from tests.unit.web.test_guide_add_start import _out, _paste, _pick_if_offered, _post, _state, _work
from tests.unit.web.test_guide_add_start import guide as guide  # noqa: F401  (fixture)
from tests.unit.web.test_guide_routes import El, Guide, has, page_body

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
    add, commit = _commands(guide.get("/guide/add/commit"))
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
    assert _commands(root) == ["git status", "git diff"]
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
