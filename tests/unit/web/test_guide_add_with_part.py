"""Persona round 3, T12: "CTE" showed on the add pages and no page defined it.

The pages of "What your SQL does" and the question pages name a part of a
WITH in plain words. The persona script `segment_totals` has two WITH parts
that read one raw table each, and one WITH part that is a fixed list, so it
opens the sql page, the clean copy card, the reuse card and the seed card.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.web.test_guide_add_cards import _answer, _card_keys, _cards, _stands, _start
from tests.unit.web.test_guide_add_start import _work
from tests.unit.web.test_guide_routes import Guide, _add_origin, _guide, has, page_body, squash


@pytest.fixture
def guide(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Guide:
    made = _guide(guide_project, guide_manifest, tmp_path)
    _add_origin(made)
    made.ready()
    return made


def test_no_sql_or_question_page_of_the_persona_script_says_cte(guide: Guide) -> None:
    _start(guide, SCRIPT, "segment_totals")
    sql = squash(page_body(guide.get("/guide/add/sql?n=0")).text())
    assert not re.search(r"\bCTEs?\b", sql), sql
    assert "The WITH part o in segment_totals reads one raw table" in sql, sql
    session = _work(guide).session
    assert session is not None
    opened: set[str] = set()
    # Open each card in order, as the person does: a card opens after the
    # cards before it have an answer. An answer can add cards.
    for _round in range(20):
        pairs = zip(_cards(guide), _card_keys(guide), strict=True)
        urls = [url for url, key in pairs if key not in session.answers]
        if not urls:
            break
        root = guide.get(urls[0])
        text = squash(page_body(root).text())
        assert not re.search(r"\bCTEs?\b", text), (urls[0], text)
        opened.add(urls[0].split("?")[0].rsplit("/", 1)[1])
        choices = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        _answer(guide, urls[0], "accept" if "accept" in choices else _stands(root))
    assert {"card_clean_copy", "card_reuse", "card_seed"} <= opened, opened
