"""The first pages of the add job: paste the SQL, say what it is for, start the branch.

Spec 16.2 "Add a new model" pages 1, 2 and 4. Each test drives the Flask app
over a copy of the `guide_shop` project, as `test_guide_routes` does. Git runs
for real, against a bare `origin` in the temporary folder. dbt does not: the
guide's runner answers the setup check, and the fake dbt of the web tests
answers the parse that each conversion of the work makes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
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
from dbtw.core.guide import ADD_PAGES
from dbtw.core.teach import GUIDE_TERMS, terms_in
from dbtw.web.guide import GuideState
from dbtw.web.guide_add import MAX_PASTE, AddWork, new_work

PASTE = "/guide/add/paste"
AREA = "/guide/add/area_pick"
BRANCH = "/guide/add/branch"
# Reads two raw tables and sums: an end model in models/marts/marketing.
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


def _pick_if_offered(guide: Guide, area: str, subject: str = "Weekly totals") -> str:
    """Pick `area` when the area page offers folders, else send only the purpose.

    A model that reads one raw table goes to the clean-up folder, and the
    area page offers no folder for it (`guide_add._offers_area`).
    """
    if page_body(guide.get(AREA)).all(has("name", "area")):
        return _pick(guide, area, subject)
    return _post(guide, AREA, {"subject": subject})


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


def primaries(root: El) -> list[str]:
    """The text of each primary button of the page body (spec 16.1.2: one action)."""
    return [
        squash(e.text())
        for e in page_body(root).all(lambda e: "primary" in e.attrs.get("class", "").split())
    ]


def next_link(root: El) -> El:
    (link,) = page_body(root).all(has("data-link", "next"))
    return link


def assert_waits_for_action(root: El, action: str, reason: str) -> None:
    """The page action is the one primary button. Next is disabled, with its reason."""
    assert primaries(root) == [copy.text(action)]
    link = next_link(root)
    assert "href" not in link.attrs and link.attrs["aria-disabled"] == "true"
    assert "primary" not in link.attrs["class"].split()
    assert _texts(root, reason) == [copy.text(reason)]


def assert_action_done(root: El, reason: str) -> None:
    """After the action, Next is the one primary button, and the reason is gone."""
    assert primaries(root) == [copy.text("guide.nav.next")]
    assert "href" in next_link(root).attrs
    assert _texts(root, reason) == []


def test_paste_and_area_each_have_one_primary_button_until_their_action(guide: Guide) -> None:
    """Spec 16.1.2: one action for each page. Next is not a second primary
    button, and it opens nothing before the action is done."""
    root = guide.get(PASTE)
    assert_waits_for_action(root, "page.paste.action", "page.paste.next_locked")
    assert _post(guide, PASTE, {"sql": WEEKLY, "name": "weekly"}) == AREA
    root = guide.get(AREA)
    assert_waits_for_action(root, "page.area_pick.action", "page.area_pick.next_locked")
    # The paste page after the paste: the action can run again, but Next leads.
    root = guide.get(PASTE)
    assert_action_done(root, "page.paste.next_locked")
    assert [squash(e.text()) for e in page_body(root).all(lambda e: e.tag == "button")] == [
        copy.text("page.paste.action")
    ]
    _pick(guide, "models/marts/marketing")
    assert_action_done(guide.get(AREA), "page.area_pick.next_locked")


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


@pytest.mark.parametrize(
    ("sql", "starts"),
    [
        # BigQuery quotes a name with backticks: with no dialect it does not parse.
        ("SELECT cost FROM `p.d.billing` WHERE cost > 0\n", "This tool could not parse"),
        ("COPY shop.orders FROM 'orders.csv'\n", "COPY loads files"),
        ("SELECT a FROM shop.orders;\nBEGIN;\n", None),
    ],
    ids=["no_parse", "copy", "model_and_transaction"],
)
def test_a_paste_refusal_shows_the_reason_of_each_statement_the_tool_cannot_use(
    guide: Guide, sql: str, starts: str | None
) -> None:
    """A statement that the engine leaves pending has its reason on the paste page.

    The paste page says "Read each reason below". A statement that does not
    parse, or that dbt has no way to do, is pending: its reason is on the
    statement, not on a Decision. Without it, the page lists no reason.
    """
    guide.get(PASTE)
    response = guide.client.post(PASTE, data={"sql": sql, "name": "billing"})
    if starts is None:
        # A model is made: the paste is not refused, and no pending reason shows.
        assert response.status_code == 303
        return
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert _texts(root, "page.paste.no_model") == [copy.text("page.paste.no_model")]
    (reason,) = _engine(root)
    assert reason.startswith(starts), reason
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
    assert options == ["models/marts/marketing", "unknown"]
    # guide_shop has one end folder and no close model: the branch page is next.
    assert _pick(guide, "models/marts/marketing") == BRANCH
    assert work.subject == "Weekly totals" and work.area == "models/marts/marketing"
    assert work.close is None

    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.name") == [
        copy.text("page.branch.name", branch="dbtw/weekly-totals", base="main", start="origin/main")
    ]
    planned = [squash(e.text()) for e in page_body(root).all(has("data-project", "command"))]
    assert planned == [
        "git status --porcelain -z -uall",
        "git fetch origin",
        "git switch --no-track -c dbtw/weekly-totals origin/main",
    ]
    # V9: the page names the start point of the switch command, in plain words.
    said = copy.text("page.branch.name", branch="b", base="main", start="origin/main")
    assert "from main on the git site of your team (origin/main)" in said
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
    _pick(guide, "models/marts/marketing")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.name") == [
        copy.text(
            "page.branch.name", branch="dbtw/weekly-totals-2", base="main", start="origin/main"
        )
    ]
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/weekly-totals-2"
    root = guide.get(BRANCH)
    assert _texts(root, "git.branch.renamed") == [
        copy.text("git.branch.renamed", name="dbtw/weekly-totals", free="dbtw/weekly-totals-2")
    ]


@pytest.mark.parametrize("subject", ["週次売上", "ведомость", "💰"])
def test_a_purpose_with_no_ascii_letter_names_the_branch_after_the_model(
    guide: Guide, subject: str
) -> None:
    _paste(guide)
    _pick(guide, "models/marts/marketing", subject)
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.name") == [
        copy.text("page.branch.name", branch="dbtw/add-weekly", base="main", start="origin/main")
    ]
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/add-weekly"


# ---------------------------------------------------------------- area


def test_area_refuses_no_subject_no_area_and_a_long_subject(guide: Guide) -> None:
    _paste(guide)
    cases = [
        ({"area": "models/marts/marketing", "subject": "  "}, "page.area_pick.no_subject"),
        ({"area": "models/marts/marketing", "subject": "x" * 81}, "page.area_pick.long_subject"),
        ({"subject": "Weekly"}, "page.area_pick.no_area"),
        ({"area": "models/staging", "subject": "Weekly"}, "page.area_pick.no_area"),
    ]
    for data, key in cases:
        root = parse(_post(guide, AREA, data, status=200))
        assert _texts(root, key) == [copy.text(key)], data
        assert _work(guide).subject == "", data
    # 80 characters is allowed.
    assert _pick(guide, "models/marts/marketing", "y" * 80) == BRANCH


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
    assert options == ["models/finance", "models/marts/marketing", "unknown"]

    assert _pick(guide, "models/marts/marketing") == BRANCH
    assert work.session.answers == {
        "assemble.layer.order_counts": ("folder:models/marts/marketing", ())
    }
    (after,) = work.session.current().models
    assert after.path == "models/marts/marketing/order_counts.sql"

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
    assert shown == [copy.text("page.area_pick.tool_picks", folder="models/marts/marketing")]
    # With an area chosen, the branch page does not say it.
    _pick(guide, "models/marts/marketing")
    assert _texts(guide.get(BRANCH), "page.area_pick.tool_picks") == []


# ---------------------------------------------------------------- branch


def _start_first_branch(guide: Guide) -> None:
    """Paste, pick the purpose "Weekly totals" and start dbtw/weekly-totals."""
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/weekly-totals"


def _paste_again(guide: Guide, subject: str) -> None:
    _paste(guide, WEEKLY, "daily")
    assert _pick(guide, "models/marts/marketing", subject) == BRANCH


def _branches(guide: Guide) -> list[str]:
    return _out(guide.project, "branch", "--list", "dbtw/*", "--format=%(refname:short)").split()


def test_a_new_paste_renames_the_empty_branch_that_the_tool_started(guide: Guide) -> None:
    start = _out(guide.project, "rev-parse", "HEAD")
    _start_first_branch(guide)
    # A refused paste in between also ends the work. The branch stays known.
    _post(guide, PASTE, {"sql": ""}, status=200)
    _paste_again(guide, "Daily totals")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.rename") == [
        copy.text("page.branch.rename", old="dbtw/weekly-totals", branch="dbtw/daily-totals")
    ]
    assert _texts(root, "page.branch.name") == []
    planned = [squash(e.text()) for e in page_body(root).all(has("data-project", "command"))]
    assert planned == [
        "git status --porcelain -z -uall",
        "git branch -m dbtw/weekly-totals dbtw/daily-totals",
    ]
    assert _texts(root, "page.branch.cmd.branch") == [copy.text("page.branch.cmd.branch")]

    assert _post(guide, BRANCH, {}) == "/guide/add/sql?n=0"
    assert _out(guide.project, "branch", "--show-current") == "dbtw/daily-totals"
    # No empty branch stays behind, and the tool commits nothing.
    assert _branches(guide) == ["dbtw/daily-totals"]
    assert _out(guide.project, "rev-parse", "HEAD") == start
    work = _work(guide)
    assert work.branch is not None and work.branch.name == "dbtw/daily-totals"
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.renamed") == [
        copy.text("page.branch.renamed", old="dbtw/weekly-totals", branch="dbtw/daily-totals")
    ]
    ran = [squash(e.text()) for e in page_body(root).all(has("data-project", "command"))]
    assert ran == planned


def test_a_new_paste_with_the_same_purpose_keeps_the_empty_branch(guide: Guide) -> None:
    _start_first_branch(guide)
    _paste_again(guide, "Weekly totals")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.keep") == [
        copy.text("page.branch.keep", branch="dbtw/weekly-totals")
    ]
    assert page_body(root).all(has("data-project", "command")) == []
    assert _post(guide, BRANCH, {}) == "/guide/add/sql?n=0"
    assert _branches(guide) == ["dbtw/weekly-totals"]
    assert _out(guide.project, "branch", "--show-current") == "dbtw/weekly-totals"


def test_a_new_paste_after_a_commit_on_the_branch_starts_a_new_branch(guide: Guide) -> None:
    _start_first_branch(guide)
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    _git(guide.project, "add", "notes.txt")
    _git(guide.project, "commit", "-q", "-m", "mine")
    _paste_again(guide, "Daily totals")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.rename") == []
    assert _texts(root, "page.branch.name") == [
        copy.text("page.branch.name", branch="dbtw/daily-totals", base="main", start="origin/main")
    ]
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/daily-totals"
    assert _branches(guide) == ["dbtw/daily-totals", "dbtw/weekly-totals"]
    assert _out(guide.project, "log", "-1", "--format=%s", "dbtw/weekly-totals") == "mine"


def test_a_new_paste_after_a_push_of_the_branch_starts_a_new_branch(guide: Guide) -> None:
    _start_first_branch(guide)
    _git(guide.project, "push", "-q", "-u", "origin", "dbtw/weekly-totals")
    _paste_again(guide, "Daily totals")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.rename") == []
    _post(guide, BRANCH, {})
    assert _branches(guide) == ["dbtw/daily-totals", "dbtw/weekly-totals"]


def test_a_new_paste_after_a_switch_away_starts_a_new_branch(guide: Guide) -> None:
    _start_first_branch(guide)
    _git(guide.project, "switch", "-q", "main")
    _paste_again(guide, "Daily totals")
    root = guide.get(BRANCH)
    assert _texts(root, "page.branch.rename") == []
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/daily-totals"
    # The tool does not change a branch that the person is not on.
    assert _branches(guide) == ["dbtw/daily-totals", "dbtw/weekly-totals"]


def test_branch_refuses_a_dirty_tree_with_the_git_text(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    root = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(root, "git.fail.dirty") == [copy.text("git.fail.dirty", files="notes.txt")]
    assert _out(guide.project, "branch", "--show-current") == "main"
    assert _work(guide).branch is None


def test_branch_shows_a_fetch_failure_with_the_git_text(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts/marketing")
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
    _pick(guide, "models/marts/marketing")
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
    _pick(guide, "models/marts/marketing")
    root = guide.get(BRANCH)
    assert _texts(root, "git.open.add") == []
    root = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(root, "git.fail.dirty") == [copy.text("git.fail.dirty", files="notes.txt")]


# ---------------------------------------------------------------- the work


def test_new_paste_clears_answers(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    work = _work(guide)
    first = work.session
    assert first is not None
    first.answer("assemble.key.weekly", "key_unknown")
    work.written.append("models/marts/marketing/weekly.sql")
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


def test_the_add_pages_run_no_dbt_parse_of_their_own(guide: Guide, fake_dbt: FakeDbt) -> None:
    """The session reads the map that the guide holds: one page runs several
    conversions, and a `dbt parse` for each one would take seconds."""
    before = guide.runner.parses()
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    guide.get(BRANCH)
    assert guide.runner.parses() == before
    assert not [c for c in fake_dbt.calls if len(c) > 1 and c[1] == "parse"]


def test_the_session_reads_the_dialect_of_dbtw_web(guide: Guide) -> None:
    _state(guide).dialect = "bigquery"
    _paste(guide)
    session = _work(guide).session
    assert session is not None and session.dialect == "bigquery"


def test_a_project_broken_after_the_paste_sends_to_setup_and_keeps_the_work(
    guide: Guide,
) -> None:
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    model = guide.project / "models" / "staging" / "shop" / "stg_shop__orders.sql"
    later = time.time() + 10
    os.utime(model, (later, later))
    guide.runner.parse = "fail"
    response = guide.client.get(BRANCH)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/guide/setup")
    # The work is kept: when the project reads again, the pages open again.
    guide.runner.parse = "ok"
    guide.ready()
    assert _work(guide).session is not None
    assert guide.client.get(BRANCH).status_code == 200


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
    pages.append(("area_pick", parse(_post(guide, AREA, {"area": "models/marts/marketing"}, 200))))
    _pick(guide, "unknown")
    pages.append(("branch", guide.get(BRANCH)))
    _post(guide, BRANCH, {})
    pages.append(("branch", guide.get(BRANCH)))
    # A new paste on the empty branch of the tool: kept, then renamed.
    _paste(guide, WEEKLY, "daily")
    _pick(guide, "unknown")
    pages.append(("branch", guide.get(BRANCH)))
    _pick(guide, "unknown", "Daily totals")
    pages.append(("branch", guide.get(BRANCH)))
    _post(guide, BRANCH, {})
    pages.append(("branch", guide.get(BRANCH)))
    # The area page that offers no folder, before and after a refused area.
    _paste(guide, ONE_TABLE["select"], "one_table")
    pages.append(("area_pick", guide.get(AREA)))
    refused = _post(guide, AREA, {"area": "models/marts/marketing", "subject": "x"}, status=200)
    pages.append(("area_pick", parse(refused)))
    for key, root in pages:
        for element in root.all(has("data-copy")):
            name = element.attrs["data-copy"]
            assert copy.pattern(name).fullmatch(squash(element.text())), (key, name)
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not any(c.isalpha() for c in loose), (key, loose)
        assert _undeclared_terms(key, root) == set(), key
        for element in root.all(has("data-term")):
            assert element.attrs["data-term"] in TERMS


def _undeclared_terms(key: str, root: El) -> set[str]:
    """The terms that the page `key` names in `root` and does not declare.

    The kicker names the job: frame, not page content (spec 16.1.7).
    """
    skipped = ("data-teach", "data-project", "data-engine")
    said = squash(
        page_body(root).text(
            lambda e: any(m in e.attrs for m in skipped) or e.attrs.get("class") == "kicker"
        )
    )
    page = DECLARED[key]
    allowed = set(page.uses) | ({page.teaches} if page.teaches else set())
    return {t.name for t in terms_in(said, GUIDE_TERMS)} - allowed


def test_the_branch_page_refusals_name_only_the_term_branch(guide: Guide) -> None:
    """The branch page teaches "branch" and nothing more. Its two texts about
    files with open changes (a refused start, and the offer of open work) name
    no later term, such as "commit"."""
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    refused = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(refused, "git.fail.dirty") == [copy.text("git.fail.dirty", files="notes.txt")]
    assert _undeclared_terms("branch", refused) == set()
    (guide.project / "notes.txt").unlink()
    _git(guide.project, "switch", "-q", "-c", "dbtw/old-work")
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    offered = guide.get(BRANCH)
    assert _texts(offered, "git.open.commit_first") == [copy.text("git.open.commit_first")]
    assert _undeclared_terms("branch", offered) == set()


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


# ---------------------------------------------------------------- review of Task 4


def test_the_branch_page_waits_for_the_area_page(guide: Guide) -> None:
    """The branch name comes from the subject, so the branch waits for the area answer."""
    _paste(guide)
    response = guide.client.get(BRANCH)
    assert response.status_code == 303 and response.headers["Location"] == AREA
    response = guide.client.post(BRANCH)
    assert response.status_code == 303 and response.headers["Location"] == AREA
    head = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=guide.project,
        check=True,
        capture_output=True,
        text=True,
    )
    assert head.stdout.strip() == "main"


@pytest.mark.parametrize("name", ["a" * 101, "a" * 300])
def test_a_long_file_name_is_refused(guide: Guide, name: str) -> None:
    root = parse(_post(guide, PASTE, {"sql": WEEKLY, "name": name}, status=200))
    assert _said_keys(root) == ["page.paste.bad_name"]
    assert _work(guide).session is None


def test_deeply_nested_sql_is_refused(guide: Guide) -> None:
    deep = "(" * 400 + "1" + ")" * 400
    sql = f"select {deep} as x from shop.orders"
    root = parse(_post(guide, PASTE, {"sql": sql, "name": "deep"}, status=200))
    assert _said_keys(root) == ["page.paste.too_deep"]
    assert _work(guide).session is None


def test_a_paste_over_the_size_limit_is_refused(guide: Guide) -> None:
    sql = WEEKLY + "\n" + "-- x\n" * (MAX_PASTE // 5 + 1)
    root = parse(_post(guide, PASTE, {"sql": sql, "name": "big"}, status=200))
    assert _said_keys(root) == ["page.paste.too_large"]
    assert _work(guide).session is None


_FORM_KEYS = (
    "page.paste.sql_label",
    "page.paste.name_label",
    "page.paste.title",
    "page.paste.action",
    # Why Next is disabled: the page has no paste yet. Not a refusal.
    "page.paste.next_locked",
)


def _said_keys(root: El) -> list[str]:
    """The paste texts on the page, without the labels of the form."""
    keys = [el.attrs["data-copy"] for el in page_body(root).all(has("data-copy"))]
    return [k for k in keys if k.startswith("page.paste.") and k not in _FORM_KEYS]


# ---------------------------------------------------------------- the lock


def test_area_is_locked_after_a_write(
    guide_project: Path, tmp_path: Path, fake_dbt: FakeDbt
) -> None:
    """A written file came from the area as it is: a new area would move the
    model to a second path, and leave the first file as a second model of the
    same name. So after the first write the area page is read only."""
    from tests.unit.web.test_guide_add_files import _answer_the_rest

    from dbtw.web import guide_files

    guide = _guide(guide_project, _two_end_folders(guide_project, fake_dbt), tmp_path)
    _add_origin(guide)
    guide.ready()
    _paste(guide, COUNTS, "order_counts")
    assert _pick(guide, "models/marts/marketing") == BRANCH
    _post(guide, BRANCH, {})
    work = _work(guide)
    assert work.session is not None
    _answer_the_rest(work.session)
    first = guide_files.preview_files(work)[0]
    assert first.path == "models/marts/marketing/order_counts.sql"
    url = f"/guide/add/file_{first.kind}?n=0"
    guide.get(url)
    _post(guide, url, {})
    assert work.written == [first.path]
    held = dict(work.session.answers)

    root = parse(_post(guide, AREA, {"area": "models/finance", "subject": "Other"}, status=200))
    assert _texts(root, "page.area_pick.locked") == [copy.text("page.area_pick.locked")]
    assert work.session.answers == held
    assert (work.area, work.subject) == ("models/marts/marketing", "Weekly totals")
    (model,) = work.session.current().models
    assert model.path == "models/marts/marketing/order_counts.sql"
    assert [item.path for item in guide_files.preview_files(work)][0] == first.path

    # Read only: no form, what the person chose, and Next is a link.
    root = guide.get(AREA)
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _texts(root, "page.area_pick.locked") == [copy.text("page.area_pick.locked")]
    assert _texts(root, "page.area_pick.chosen") == [
        copy.text("page.area_pick.chosen", folder="models/marts/marketing")
    ]
    assert _texts(root, "page.area_pick.chosen_subject") == [
        copy.text("page.area_pick.chosen_subject", subject="Weekly totals")
    ]
    (link,) = page_body(root).all(has("data-link", "next"))
    assert link.attrs["href"] == BRANCH


def test_area_with_no_folder_is_locked_after_a_write(guide: Guide) -> None:
    """The lock holds for "I do not know" too: the tool's folder is in the file."""
    from tests.unit.web.test_guide_add_files import _answer_the_rest

    from dbtw.web import guide_files

    _paste(guide)
    _pick(guide, "unknown")
    _post(guide, BRANCH, {})
    work = _work(guide)
    assert work.session is not None
    _answer_the_rest(work.session)
    first = guide_files.preview_files(work)[0]
    url = f"/guide/add/file_{first.kind}?n=0"
    guide.get(url)
    _post(guide, url, {})

    root = parse(
        _post(guide, AREA, {"area": "models/marts/marketing", "subject": "Other"}, status=200)
    )
    assert _texts(root, "page.area_pick.locked") == [copy.text("page.area_pick.locked")]
    assert work.area is None and work.subject == "Weekly totals"
    root = guide.get(AREA)
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _texts(root, "page.area_pick.tool_picks") == [
        copy.text("page.area_pick.tool_picks", folder="models/marts/marketing")
    ]


# ---------------------------------------------------------------- no area to choose

# Each makes one model that reads one raw table: a clean-up model, which the
# engine puts in the team's folder for clean-up models (spec 6.6.1, 6.6.2).
# The area is for end models (6.6.3), so the area page offers no folder.
ONE_TABLE = {
    "merge": (
        "MERGE INTO dim_c USING shop.customers s ON dim_c.id = s.id "
        "WHEN MATCHED THEN UPDATE SET name = s.name "
        "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (s.id, s.name);\n"
    ),
    "select": "SELECT id, name FROM shop.customers\n",
    "truncate_insert": (
        "TRUNCATE TABLE daily;\nINSERT INTO daily SELECT ordered_at, amount FROM shop.orders;\n"
    ),
}


@pytest.mark.parametrize("sql", list(ONE_TABLE.values()), ids=list(ONE_TABLE))
def test_area_page_offers_no_folder_that_the_tool_does_not_use(guide: Guide, sql: str) -> None:
    _paste(guide, sql, "one_table")
    work = _work(guide)
    assert work.session is not None
    models = work.session.current().models
    assert models and all(m.path.startswith("models/staging/") for m in models)
    root = guide.get(AREA)
    assert page_body(root).all(has("name", "area")) == []
    assert _texts(root, "page.area_pick.lead") == []
    assert _texts(root, "page.area_pick.no_choice") == [copy.text("page.area_pick.no_choice")]
    assert _texts(root, "page.area_pick.placed") == [
        copy.text("page.area_pick.placed", model=m.name, folder=str(Path(m.path).parent))
        for m in models
    ]
    assert page_body(root).all(has("name", "subject"))

    # An area that the page does not offer is refused: the tool would not use it.
    root = parse(
        _post(guide, AREA, {"area": "models/marts/marketing", "subject": "Daily"}, status=200)
    )
    assert _texts(root, "page.area_pick.not_offered") == [copy.text("page.area_pick.not_offered")]
    assert work.subject == ""

    assert _post(guide, AREA, {"subject": "Daily"}) == BRANCH
    assert (work.area, work.subject, work.session.answers) == (None, "Daily", {})
    assert [m.path for m in work.session.current().models] == [m.path for m in models]
    # The area page said where each model goes: the branch page does not say
    # that the person selected no area.
    assert _texts(guide.get(BRANCH), "page.area_pick.tool_picks") == []


def test_a_paste_whose_files_cannot_be_made_leaves_no_work(
    guide: Guide, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One error in the preview of the files stops at that request.

    Every add page lists the file pages, so a work kept with a broken preview
    would give the same error on each later page, the paste page too.
    """
    from dbtw.web import guide_files

    def broken(*_args: object) -> object:
        raise RuntimeError("emit failed")

    monkeypatch.setattr(guide_files, "_emitted", broken)
    guide.get(PASTE)
    with pytest.raises(RuntimeError, match="emit failed"):
        guide.client.post(PASTE, data={"sql": WEEKLY, "name": "weekly"})
    assert _work(guide).session is None
    monkeypatch.undo()
    assert guide.client.get(PASTE).status_code == 200
    _paste(guide)
    assert _work(guide).session is not None


def test_files_that_dbt_wrote_do_not_block_the_branch(guide: Guide) -> None:
    """dbt writes target/, logs/ and .user.yml in the project folder (issue #69).

    They are not the work of the person. The tool keeps them out of git, in
    the exclude file of the repository, and starts the branch.
    """
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    for name in ("logs/dbt.log", "target/manifest.json", ".user.yml"):
        path = guide.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    _post(guide, BRANCH, {})
    assert _out(guide.project, "branch", "--show-current") == "dbtw/weekly-totals"
    exclude = (guide.project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    # The project keeps target/ out of git already, so it is not added.
    assert {"/logs/", "/.user.yml"} <= set(exclude.splitlines())
    assert _out(guide.project, "status", "--porcelain") == ""


def test_a_file_of_the_person_still_blocks_beside_dbt_files(guide: Guide) -> None:
    _paste(guide)
    _pick(guide, "models/marts/marketing")
    (guide.project / "logs").mkdir(exist_ok=True)
    (guide.project / "logs" / "dbt.log").write_text("x\n", encoding="utf-8")
    (guide.project / "notes.txt").write_text("mine\n", encoding="utf-8")
    root = parse(_post(guide, BRANCH, {}, status=200))
    assert _texts(root, "git.fail.dirty") == [copy.text("git.fail.dirty", files="notes.txt")]
    assert _out(guide.project, "branch", "--show-current") == "main"


def test_area_folds_the_folders_after_the_first_twelve(
    guide: Guide, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Persona test on spellbook: the area page showed about 160 folders (issue #76)."""
    many = [f"models/marts/f{index:02d}" for index in range(20)]
    monkeypatch.setattr("dbtw.web.guide_add._end_folders", lambda state: many)
    monkeypatch.setattr("dbtw.web.guide_add._offers_area", lambda work, state: True)
    _paste(guide)
    root = guide.get(AREA)
    options = [e.attrs["value"] for e in page_body(root).all(has("name", "area"))]
    # Each folder can still be chosen.
    assert options == [*many, "unknown"]
    (more,) = page_body(root).all(has("data-more"))
    assert "open" not in more.attrs
    folded = [e.attrs["value"] for e in more.all(has("name", "area"))]
    assert folded == many[12:]
    assert copy.text("page.area_pick.more", count="8") in squash(more.text())
