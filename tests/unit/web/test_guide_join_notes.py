"""The notes of the join check on the guide (persona rounds after S4, finding 8).

Each note shows on the page of the SQL of its model, in a CAUTION box as the
reuse CAUTION of a card, and as one line of the pull request summary. A model
with no note shows no box and no line.
"""

from __future__ import annotations

from tests.unit.web.test_guide_add_files import CLEAN, _start
from tests.unit.web.test_guide_add_start import _work
from tests.unit.web.test_guide_add_start import guide as guide  # noqa: F401  (fixture)
from tests.unit.web.test_guide_add_turn import _build, _summary, _write_all
from tests.unit.web.test_guide_routes import Guide, has, page_body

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
