"""The first pages of the add job: paste the SQL, say what it is for, start the branch.

Spec 16.2 "Add a new model" pages 1, 2 and 4. Each test drives the Flask app
over a copy of the `guide_shop` project, as `test_guide_routes` does. Git runs
for real, against a bare `origin` in the temporary folder. dbt does not: the
guide's runner answers the setup check, and the fake dbt of the web tests
answers the parse that each conversion of the work makes.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tests.contexts import edited_map
from tests.fake_dbt import FakeDbt, parsed
from tests.unit.web.test_guide_routes import (
    TERMS,
    El,
    Guide,
    _add_origin,
    _git,
    _guide,
    has,
    page_body,
    parse,
    squash,
)

from dbtw.core import copy
from dbtw.core.dbtrun import Completed
from dbtw.core.guide import ADD_PAGES
from dbtw.core.teach import GUIDE_TERMS, terms_in
from dbtw.web.guide import GuideState
from dbtw.web.guide_add import AddWork, new_work

PASTE = "/guide/add/paste"
AREA = "/guide/add/area_pick"
BRANCH = "/guide/add/branch"
# Reads two raw tables and sums: an end model in models/marts.
WEEKLY = (
    "SELECT o.customer_id, sum(o.amount) AS total FROM shop.orders o\n"
    "JOIN shop.customers c ON c.id = o.customer_id GROUP BY o.customer_id\n"
)
# Reads a team model and nothing reads it: an end model, and with two end
# folders the engine asks where it goes.
COUNTS = "SELECT customer_id, count(*) AS orders FROM stg_shop__orders GROUP BY customer_id\n"
DECLARED = {page.key: page for page in ADD_PAGES}


@pytest.fixture
def guide(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Guide:
    made = _guide(guide_project, guide_manifest, tmp_path)
    _add_origin(made)
    made.ready()
    return made


def _state(guide: Guide) -> GuideState:
    state = guide.client.application.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    return state


def _work(guide: Guide) -> AddWork:
    work = _state(guide).add
    assert work is not None
    return work


def _post(guide: Guide, url: str, data: dict[str, str], status: int = 303) -> str:
    """POST `data` to `url`. A 303 returns its Location; a 200 returns the page."""
    response = guide.client.post(url, data=data)
    assert response.status_code == status, (url, response.status_code)
    if status == 303:
        return response.headers["Location"]
    return response.get_data(as_text=True)


def _texts(root: El, key: str) -> list[str]:
    return [squash(e.text()) for e in root.all(has("data-copy", key))]


def _engine(root: El) -> list[str]:
    return [squash(e.text()) for e in page_body(root).all(has("data-engine"))]


def _out(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _paste(guide: Guide, sql: str = WEEKLY, name: str = "weekly") -> None:
    guide.get(PASTE)
    assert _post(guide, PASTE, {"sql": sql, "name": name}) == AREA


def _pick(guide: Guide, area: str, subject: str = "Weekly totals") -> str:
    return _post(guide, AREA, {"area": area, "subject": subject})


def _two_end_folders(project: Path, fake_dbt: FakeDbt) -> Path:
    """Give the project a second end folder, `models/finance`, and return its map.

    The map goes to the guide (its setup parse) and to the fake dbt (the parse
    of each conversion), so both read the same project.
    """
    finance = project / "models" / "finance"
    finance.mkdir()
    (finance / "fct_payments.sql").write_text(
        "select * from {{ ref('stg_shop__orders') }}\n", encoding="utf-8"
    )
    declared = "models/staging/shop/_shop__sources.yml"
    made = edited_map(
        project,
        "guide_shop",
        models={
            "models/staging/shop/stg_shop__orders.sql": None,
            "models/staging/shop/stg_shop__customers.sql": None,
            "models/marts/marketing/fct_orders.sql": "table",
            "models/marts/marketing/dim_customers.sql": "table",
            "models/finance/fct_payments.sql": "table",
        },
        sources=[(declared, "shop", "orders"), (declared, "shop", "customers")],
        reads={
            "stg_shop__orders": ["shop.orders"],
            "stg_shop__customers": ["shop.customers"],
            "fct_orders": ["stg_shop__orders"],
            "dim_customers": ["stg_shop__customers"],
            "fct_payments": ["stg_shop__orders"],
        },
    )
    fake_dbt.maps[project] = made
    return made


# ---------------------------------------------------------------- paste


def test_paste_refusals_stay_on_the_paste_page(guide: Guide) -> None:
    guide.get(PASTE)
    refusals = {
        "": "page.paste.empty",
        "   \n\t": "page.paste.empty",
        "-- only a comment\n/* and another */\n": "page.paste.no_statement",
        "select version() from information_schema.tables;\n": "page.paste.no_model",
    }
    for sql, key in refusals.items():
        root = parse(_post(guide, PASTE, {"sql": sql, "name": ""}, status=200))
        assert _texts(root, key) == [copy.text(key)], (sql, key)
        assert _work(guide).session is None, sql
        # The box keeps what the person typed.
        (box,) = page_body(root).all(lambda e: e.tag == "textarea")
        assert box.text() == sql
        # No later page opens.
        for url in (AREA, BRANCH, "/guide/add/sql?n=0"):
            response = guide.client.get(url)
            assert response.status_code == 303 and response.headers["Location"] == PASTE
    # The system-only refusal shows the engine's own reason, and only that.
    root = parse(
        _post(guide, PASTE, {"sql": "select version() from information_schema.tables;\n"}, 200)
    )
    (reason,) = _engine(root)
    assert reason.startswith("this query reads only system tables of the database")
    assert "information_schema.tables" in reason
    # A file name that cannot name a model is refused, with no session.
    for name in ("a b", "../up", ".hidden", "9lives"):
        root = parse(_post(guide, PASTE, {"sql": WEEKLY, "name": name}, status=200))
        assert _texts(root, "page.paste.bad_name") == [copy.text("page.paste.bad_name")], name
        assert _work(guide).session is None


def test_paste_with_no_name_is_pasted_sql(guide: Guide) -> None:
    guide.get(PASTE)
    assert _post(guide, PASTE, {"sql": WEEKLY, "name": "  "}) == AREA
    work = _work(guide)
    assert sorted(p.name for p in work.sql_dir.iterdir()) == ["pasted.sql"]
    assert work.session is not None
    assert [m.name for m in work.session.current().models] == ["pasted"]


def test_paste_then_area_then_branch_happy_path(guide: Guide) -> None:
    start = _out(guide.project, "rev-parse", "HEAD")
    _paste(guide)
    work = _work(guide)
    assert sorted(p.name for p in work.sql_dir.iterdir()) == ["weekly.sql"]
    root = guide.get(AREA)
    options = [e.attrs["value"] for e in page_body(root).all(has("name", "area"))]
    assert options == ["models/marts", "unknown"]
    # guide_shop has one end folder and no close model: the branch page is next.
    assert _pick(guide, "models/marts") == BRANCH
    assert work.subject == "Weekly totals" and work.area == "models/marts"
    assert work.close is None

    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.name") == [
        copy.text("page.branch.name", branch="dbtw/weekly-totals", base="main")
    ]
    planned = [squash(e.text()) for e in page_body(root).all(has("data-project", "command"))]
    assert planned == [
        "git status --porcelain -z -uall",
        "git fetch origin",
        "git switch --no-track -c dbtw/weekly-totals origin/main",
    ]
    (form,) = page_body(root).all(lambda e: e.tag == "form")
    assert form.attrs["action"] == BRANCH
    assert squash(form.text()) == copy.text("page.branch.action")

    assert _post(guide, BRANCH, {}) == "/guide/add/sql?n=0"
    assert _out(guide.project, "branch", "--show-current") == "dbtw/weekly-totals"
    # The tool commits nothing.
    assert _out(guide.project, "rev-parse", "HEAD") == start
    assert work.branch is not None and work.branch.name == "dbtw/weekly-totals"

    # Back on the branch page: the branch, and the commands that ran. No action.
    root = guide.get(BRANCH)
    assert _texts(root, "page.turn.branch.lead") == [
        copy.text("page.turn.branch.lead", branch="dbtw/weekly-totals")
    ]
    ran = [squash(e.text()) for e in page_body(root).all(has("data-project", "command"))]
    assert ran == planned
    assert page_body(root).all(lambda e: e.tag == "form") == []


def test_branch_name_in_use_shows_the_free_name(guide: Guide) -> None:
    _git(guide.project, "branch", "dbtw/weekly-totals")
    _paste(guide)
    _pick(guide, "models/marts")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.name") == [
        copy.text("page.branch.name", branch="dbtw/weekly-totals-2", base="main")
    ]
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/weekly-totals-2"
    root = guide.get(BRANCH)
    assert _texts(root, "git.branch.renamed") == [
        copy.text("git.branch.renamed", name="dbtw/weekly-totals", free="dbtw/weekly-totals-2")
    ]


# ---------------------------------------------------------------- area


def test_area_refuses_no_subject_no_area_and_a_long_subject(guide: Guide) -> None:
    _paste(guide)
    cases = [
        ({"area": "models/marts", "subject": "  "}, "page.area_pick.no_subject"),
        ({"area": "models/marts", "subject": "x" * 81}, "page.area_pick.long_subject"),
        ({"subject": "Weekly"}, "page.area_pick.no_area"),
        ({"area": "models/staging", "subject": "Weekly"}, "page.area_pick.no_area"),
    ]
    for data, key in cases:
        root = parse(_post(guide, AREA, data, status=200))
        assert _texts(root, key) == [copy.text(key)], data
        assert _work(guide).subject == "", data
    # 80 characters is allowed.
    assert _pick(guide, "models/marts", "y" * 80) == BRANCH


def test_area_answers_the_layer_question_of_the_end_model(
    guide_project: Path, guide_manifest: Path, tmp_path: Path, fake_dbt: FakeDbt
) -> None:
    made_map = _two_end_folders(guide_project, fake_dbt)
    guide = _guide(guide_project, made_map, tmp_path)
    _add_origin(guide)
    guide.ready()
    _paste(guide, COUNTS, "order_counts")
    work = _work(guide)
    assert work.session is not None
    # The engine proposes models/finance and asks.
    (before,) = work.session.current().models
    assert before.path == "models/finance/order_counts.sql"
    root = guide.get(AREA)
    options = [e.attrs["value"] for e in page_body(root).all(has("name", "area"))]
    assert options == ["models/finance", "models/marts", "unknown"]

    assert _pick(guide, "models/marts") == BRANCH
    assert work.session.answers == {"assemble.layer.order_counts": ("folder:models/marts", ())}
    (after,) = work.session.current().models
    assert after.path == "models/marts/order_counts.sql"

    # A second pick replaces the answer of the first.
    assert _pick(guide, "models/finance") == BRANCH
    assert work.session.answers == {"assemble.layer.order_counts": ("folder:models/finance", ())}
    # "I do not know" takes back the answer that the area page gave.
    assert _pick(guide, "unknown") == BRANCH
    assert work.session.answers == {}
    assert work.area is None


def test_area_unknown_names_the_folder_the_tool_uses(guide: Guide) -> None:
    _paste(guide)
    assert _pick(guide, "unknown") == BRANCH
    assert _work(guide).area is None
    root = guide.get(BRANCH)
    shown = _texts(root, "page.area_pick.tool_picks")
    assert shown == [copy.text("page.area_pick.tool_picks", folder="models/marts")]
    # With an area chosen, the branch page does not say it.
    _pick(guide, "models/marts")
    assert _texts(guide.get(BRANCH), "page.area_pick.tool_picks") == []


# ---------------------------------------------------------------- branch


def test_branch_refuses_a_dirty_tree_with_the_git_text(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts")
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    root = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(root, "git.fail.dirty") == [copy.text("git.fail.dirty")]
    assert _out(guide.project, "branch", "--show-current") == "main"
    assert _work(guide).branch is None


def test_branch_shows_a_fetch_failure_with_the_git_text(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts")
    _git(guide.project, "remote", "set-url", "origin", str(guide.project.parent / "gone.git"))
    root = guide.get(BRANCH)
    assert _texts(root, "git.fail.fetch") == [copy.text("git.fail.fetch")]
    root = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(root, "git.fail.fetch")
    assert _out(guide.project, "branch", "--show-current") == "main"


def test_branch_offers_open_work_on_a_dbtw_branch(guide: Guide) -> None:
    _git(guide.project, "switch", "-q", "-c", "dbtw/old-work")
    marts = guide.project / "models" / "marts" / "marketing"
    (marts / "fct_orders.sql").write_text("select 2\n", encoding="utf-8")
    _paste(guide)
    _pick(guide, "models/marts")
    root = guide.get(BRANCH)
    assert _texts(root, "git.open.add") == [copy.text("git.open.add", branch="dbtw/old-work")]
    assert _texts(root, "git.open.commit_first") == [copy.text("git.open.commit_first")]
    # No new branch is offered, so no switch command is shown.
    assert _texts(root, "page.branch.name") == []
    assert _post(guide, BRANCH, {}) == "/guide/add/sql?n=0"
    assert _out(guide.project, "branch", "--show-current") == "dbtw/old-work"
    assert _out(guide.project, "branch", "--list", "dbtw/weekly*") == ""
    work = _work(guide)
    assert work.branch is not None and work.branch.name == "dbtw/old-work"
    assert work.branch.commands == ()
    # The file stays changed: the tool did not stash or reset.
    assert (marts / "fct_orders.sql").read_text(encoding="utf-8") == "select 2\n"


def test_open_work_on_another_branch_is_not_offered(guide: Guide) -> None:
    _git(guide.project, "switch", "-q", "-c", "feat/mine")
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    _paste(guide)
    _pick(guide, "models/marts")
    root = guide.get(BRANCH)
    assert _texts(root, "git.open.add") == []
    root = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(root, "git.fail.dirty") == [copy.text("git.fail.dirty")]


# ---------------------------------------------------------------- the work


def test_new_paste_clears_answers(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts")
    work = _work(guide)
    first = work.session
    assert first is not None
    first.answer("assemble.key.weekly", "key_unknown")
    work.written.append("models/marts/weekly.sql")
    assert first.answers
    _paste(guide, WEEKLY, "weekly")
    assert work.session is not None and work.session is not first
    assert work.session.answers == {}
    assert work.reviews == {} and work.written == []
    assert work.subject == "" and work.area is None and work.close is None
    assert work.branch is None
    # A refused paste also ends the old work.
    _post(guide, PASTE, {"sql": ""}, status=200)
    assert work.session is None


def test_stale_answer_is_dropped_and_the_page_says_which(guide: Guide) -> None:
    _paste(guide)
    work = _work(guide)
    assert work.session is not None
    # An answer to a question that the conversion does not ask: stale.
    stale_key = "assemble.key.gone"
    work.session.answers[stale_key] = ("key_unknown", ())
    root = guide.get(AREA)
    assert _texts(root, "page.add.dropped") == [copy.text("page.add.dropped")]
    shown = [squash(e.text()) for e in page_body(root).all(has("data-project", "dropped"))]
    assert shown == [stale_key]
    assert stale_key not in work.session.answers
    # Said once: the next page does not say it again.
    assert _texts(guide.get(AREA), "page.add.dropped") == []


def test_context_failure_sends_to_the_paste_page_with_the_text(
    guide: Guide, fake_dbt: FakeDbt
) -> None:
    _paste(guide)
    _pick(guide, "models/marts")
    fake_dbt.parse = Completed(1, "Compilation Error in model weekly", "")
    for url in (AREA, BRANCH, "/guide/add/sql?n=0", "/guide/add/build"):
        response = guide.client.get(url)
        assert response.status_code == 303, url
        assert response.headers["Location"] == PASTE
    response = guide.client.post(BRANCH)
    assert response.status_code == 303 and response.headers["Location"] == PASTE
    root = guide.get(PASTE)
    (said,) = page_body(root).all(has("data-paste-problem"))
    (key_element,) = said.all(has("data-copy"))
    key = key_element.attrs["data-copy"]
    assert key.startswith("setup.fail.")
    assert copy.pattern(key).fullmatch(squash(key_element.text()))
    # The work is kept: when the project reads again, the pages open again.
    fake_dbt.parse = None
    assert guide.client.get(BRANCH).status_code == 200


def test_paste_refuses_a_project_that_dbt_cannot_read(guide: Guide, fake_dbt: FakeDbt) -> None:
    guide.get(PASTE)
    fake_dbt.parse = Completed(1, "Compilation Error in model weekly", "")
    root = parse(_post(guide, PASTE, {"sql": WEEKLY, "name": "weekly"}, status=200))
    (said,) = page_body(root).all(has("data-paste-problem"))
    assert said.all(has("data-copy"))[0].attrs["data-copy"].startswith("setup.fail.")
    assert _work(guide).session is None


# ---------------------------------------------------------------- the words


def test_add_start_pages_say_only_copy_and_declared_terms(guide: Guide) -> None:
    """Every sentence is copy, a term, project data or engine prose (spec 16.1.4).

    Each page is read in the states that change it: before and after an action.
    """
    marked = ("data-copy", "data-term", "data-project", "data-teach", "data-engine")
    pages: list[tuple[str, El]] = [("paste", guide.get(PASTE))]
    refused = _post(guide, PASTE, {"sql": "-- c\n"}, status=200)
    pages.append(("paste", parse(refused)))
    _paste(guide)
    pages.append(("area_pick", guide.get(AREA)))
    pages.append(("area_pick", parse(_post(guide, AREA, {"area": "models/marts"}, 200))))
    _pick(guide, "unknown")
    pages.append(("branch", guide.get(BRANCH)))
    _post(guide, BRANCH, {})
    pages.append(("branch", guide.get(BRANCH)))
    skipped = ("data-teach", "data-project", "data-engine")
    for key, root in pages:
        page = DECLARED[key]
        for element in root.all(has("data-copy")):
            name = element.attrs["data-copy"]
            assert copy.pattern(name).fullmatch(squash(element.text())), (key, name)
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not any(c.isalpha() for c in loose), (key, loose)
        # The kicker names the job: frame, not page content (spec 16.1.7).
        said = squash(
            page_body(root).text(
                lambda e: any(m in e.attrs for m in skipped) or e.attrs.get("class") == "kicker"
            )
        )
        used = {t.name for t in terms_in(said, GUIDE_TERMS)}
        allowed = set(page.uses) | ({page.teaches} if page.teaches else set())
        assert used <= allowed, (key, used - allowed)
        for element in root.all(has("data-term")):
            assert element.attrs["data-term"] in TERMS


# ---------------------------------------------------------------- dbtw web <sql>


def test_web_sql_argument_fills_the_paste_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guide: Guide
) -> None:
    from dbtw.cli.main import main

    served: list[tuple[object, str]] = []

    def spy(app: object, host: str, port: int, open_browser: bool, path: str = "/") -> None:
        served.append((app, path))

    monkeypatch.setattr("dbtw.web.app.serve", spy)
    project = tmp_path / "checkout"
    shutil.copytree(Path(__file__).parents[2] / "fixtures" / "projects" / "jaffle_shop", project)
    parsed(project)
    sql = tmp_path / "weekly_orders.sql"
    sql.write_text(WEEKLY, encoding="utf-8")
    assert main(["web", str(sql), "--project", str(project), "--no-browser"]) == 0
    ((app, path),) = served
    assert path == PASTE
    state = app.config["dbtw_guide"]  # type: ignore[attr-defined]
    assert isinstance(state, GuideState)
    assert state.add is not None
    assert (state.add.draft, state.add.draft_name) == (WEEKLY, "weekly_orders")
    assert state.add.session is None

    # The paste page shows the draft in its boxes.
    _state(guide).add = new_work(WEEKLY, "weekly_orders")
    root = guide.get(PASTE)
    (box,) = page_body(root).all(lambda e: e.tag == "textarea")
    assert box.text() == WEEKLY
    (name,) = page_body(root).all(has("name", "name"))
    assert name.attrs["value"] == "weekly_orders"
