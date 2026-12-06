"""The notes of the join check on the guide (persona rounds after S4, finding 8).

Each note shows on the page of the SQL of its model, in a CAUTION box as the
reuse CAUTION of a card, and as one line of the pull request summary. A model
with no note shows no box and no line.
"""

from __future__ import annotations

from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.web.test_guide_add_files import CLEAN, _start
from tests.unit.web.test_guide_add_start import _work
from tests.unit.web.test_guide_add_start import guide as guide  # noqa: F401  (fixture)
from tests.unit.web.test_guide_add_turn import _build, _summary, _write_all
from tests.unit.web.test_guide_routes import El, Guide, has, page_body, squash

from dbtw.core import copy

JOINED = (
    "SELECT o.customer_id, SUM(o.amount) AS total FROM shop.orders AS o\n"
    "JOIN shop.order_items AS i ON i.order_id = o.customer_id GROUP BY o.customer_id\n"
)
MISMATCH = copy.text(
    "engine.join.key_mismatch", a="o", b="i", a_column="o.customer_id", b_column="i.order_id"
)
FAN_OUT = copy.text("engine.join.fan_out", aggregate="SUM(o.amount)", a="o", b="i")


def _boxes(guide: Guide) -> list[str]:
    """The text of each join box of the sql page. A span in backticks shows as code."""
    root = guide.get("/guide/add/sql?n=0")
    boxes = page_body(root).all(has("data-caution", "join"))
    for box in boxes:
        assert box.all(lambda e: e.tag == "code"), box.text()
    return [e.text() for e in boxes]


def _shown(note: str) -> str:
    return f"CAUTION: {note}".replace("`", "")


def test_the_sql_page_shows_each_join_note_in_a_caution_box(guide: Guide) -> None:
    _start(guide, JOINED, {})
    assert _boxes(guide) == [_shown(MISMATCH), _shown(FAN_OUT)]


def test_the_sql_page_of_a_right_join_shows_no_box(guide: Guide) -> None:
    # p.order_id = o.id, and the team tests id of shop.orders through
    # stg_shop__orders (`id as order_id`).
    _start(guide, CLEAN, {})
    assert _boxes(guide) == []


def test_the_summary_has_one_line_for_each_join_note(guide: Guide) -> None:
    _start(guide, JOINED, {})
    (model,) = [m for m in _work(guide).session.current().models if m.source_indices]  # type: ignore[union-attr]
    _write_all(guide)
    _build(guide)
    lines = _summary(guide)
    expected = [
        copy.text("add.summary.join", model=model.name, note=MISMATCH),
        copy.text("add.summary.join", model=model.name, note=FAN_OUT),
    ]
    assert [line for line in lines if line.startswith("Check this join")] == expected
    # The reviewer reads plain sentences, with no label "CAUTION:" (U6).
    assert not [line for line in lines if "CAUTION" in line]


def test_the_summary_of_a_right_join_has_no_join_line(guide: Guide) -> None:
    _start(guide, CLEAN, {})
    _write_all(guide)
    _build(guide)
    assert not [line for line in _summary(guide) if line.startswith("Check this join")]


# ---------------------------------------------------------------- what to do (round 7, Y1)
#
# Persona round 7 (Y1, 5 of 5): the join CAUTION gave no action, so each
# person wrote, built and pushed the join. The sql page says what to do
# before the review, and the build page sends the person to the sample rows
# with the join in mind. The script is the script of the add job e2e test.

PASTE = "/guide/add/paste"
BUILD = "/guide/add/build"


def _join_action(root: El) -> El | None:
    found = page_body(root).all(has("data-join-action"))
    return found[0] if found else None


def _said(root: El, key: str) -> list[str]:
    return [squash(e.text()) for e in page_body(root).all(has("data-copy", key))]


def test_the_sql_page_says_what_to_do_about_a_join_before_the_review(guide: Guide) -> None:
    _start(guide, SCRIPT, {})
    root = guide.get("/guide/add/sql?n=0")
    action = _join_action(root)
    assert action is not None
    assert _said(root, "page.sql.join.wrong") == [
        "If the join is wrong, change your SQL and paste it again."
    ]
    assert _said(root, "page.sql.join.again") == ["A new paste starts this job again."]
    assert _said(root, "page.sql.join.right") == [
        "If the join is right, go on. Tell your reviewer why."
    ]
    (link,) = action.all(lambda e: e.tag == "a")
    assert link.attrs["href"] == PASTE
    assert squash(link.text()) == copy.text("page.paste.title")
    # The action comes under the last CAUTION box of the join check.
    text = squash(page_body(root).text())
    assert text.rindex("CAUTION:") < text.index(copy.text("page.sql.join.wrong"))


def test_the_sql_page_of_a_right_join_says_no_join_action(guide: Guide) -> None:
    _start(guide, CLEAN, {})
    root = guide.get("/guide/add/sql?n=0")
    assert _join_action(root) is None
    assert _said(root, "page.sql.join.wrong") == []


def test_a_new_paste_from_the_join_action_starts_the_job_again(guide: Guide) -> None:
    """The words "A new paste starts this job again" are true: the paste ends
    the answers, the area and the branch step of the old work."""
    _start(guide, SCRIPT, {})
    work = _work(guide)
    assert work.session is not None and work.session.answers
    assert work.branch is not None
    response = guide.client.post(PASTE, data={"sql": CLEAN, "name": "weekly"})
    assert response.status_code == 303
    assert work.session is not None and not work.session.answers
    assert work.branch is None and work.subject == "" and work.written == []
    # The sql page does not open: the job starts again at the area page.
    response = guide.client.get("/guide/add/sql?n=0")
    assert response.status_code == 303
    assert response.headers["Location"] == "/guide/add/area_pick"


def _sql_step(guide: Guide) -> str:
    (counter,) = page_body(guide.get("/guide/add/sql?n=0")).all(
        has("data-copy", "guide.step.position")
    )
    return squash(counter.text()).split()[1]


def test_the_build_page_shows_the_join_line_above_the_rows(guide: Guide) -> None:
    _start(guide, SCRIPT, {})
    step = _sql_step(guide)
    assert step.isdigit()
    _write_all(guide)
    _build(guide)
    root = guide.get(BUILD)
    line = copy.text("page.build.rows.join", step=step)
    assert line == (
        f"The tool found a join to check on step {step}. Look at these rows with that join in mind."
    )
    assert _said(root, "page.build.rows.join") == [line]
    samples = page_body(root).all(has("data-sample"))
    assert samples
    text = squash(page_body(root).text())
    assert text.index(line) < text.index(squash(samples[0].text()))


def test_the_build_page_of_a_right_join_shows_no_join_line(guide: Guide) -> None:
    _start(guide, CLEAN, {})
    _write_all(guide)
    _build(guide)
    root = guide.get(BUILD)
    assert page_body(root).all(has("data-sample"))
    assert _said(root, "page.build.rows.join") == []


def test_the_build_page_shows_no_join_line_before_a_build(guide: Guide) -> None:
    _start(guide, SCRIPT, {})
    _write_all(guide)
    assert _said(guide.get(BUILD), "page.build.rows.join") == []


def test_the_sql_page_shows_a_file_read_in_its_own_caution_box(guide: Guide) -> None:
    """Issue #102: a model that reads a file itself gets a box, and no join action."""
    _start(guide, "SELECT name FROM read_csv_auto('data/people.csv')\n", {})
    root = guide.get("/guide/add/sql?n=0")
    (box,) = page_body(root).all(has("data-caution", "file"))
    assert "reads the file data/people.csv itself" in squash(box.text())
    assert page_body(root).all(has("data-caution", "join")) == []
