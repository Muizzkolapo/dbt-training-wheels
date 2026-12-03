"""The walk over a script that reads only system tables.

The conversion builds no model. The first screen must still say why, in both
registers, and every sentence on it must be one that the engine wrote.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from tests.unit.web.conftest import Walk
from tests.unit.web.engine_strings import engine_strings
from tests.unit.web.page import normalised, read

SYSTEM_ONLY = "SELECT table_name FROM information_schema.tables"


def test_the_first_screen_says_why_a_system_only_script_makes_no_model(
    walk: Walk, sql_script: Callable[[str], Path], out_dir: Path
) -> None:
    _app, client, session = walk(sql_script(SYSTEM_ONLY))

    response = client.get("/")

    assert response.status_code == 200
    page = read(response.get_data(as_text=True))
    refusal = next(d for d in session.view().change.decisions if "system_only" in d.key)
    shown = [normalised(run) for run in page.engine]
    assert normalised(refusal.reason) in shown
    assert normalised(refusal.plain_reason) in shown
    assert normalised(refusal.action) in shown
    produced = engine_strings(session, out_dir)
    assert [run for run in page.engine if normalised(run) not in produced] == []


def test_the_first_screen_of_a_script_with_a_model_has_no_refusal(
    walk: Walk, sql_script: Callable[[str], Path]
) -> None:
    _app, client, _session = walk(sql_script("SELECT order_id FROM stg_orders"))

    html = client.get("/").get_data(as_text=True)

    assert "Not a model" not in html
