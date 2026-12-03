"""The old walk shows the clean-copy card through its existing question screen.

The card is one more tier-2 question. Its screen renders, an answer of the
kind `accept` is applied, and the session then holds the clean copy as a
model of its own.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from tests.unit.web.conftest import Walk

# `raw.extra` is a raw table that jaffle_shop declares no source for and
# has no clean-up model of.
SCRIPT = (
    "CREATE TABLE paid AS SELECT o.id, x.note FROM main.raw_orders AS o "
    "JOIN raw.extra AS x ON x.id = o.id"
)
KEY = "assemble.clean_copy.paid.raw.extra"


def test_the_clean_copy_card_renders_and_accept_lifts_the_step(
    walk: Walk, sql_script: Callable[[str], Path]
) -> None:
    _app, client, session = walk(sql_script(SCRIPT))
    questions = [d.key for d in session.view().change.decisions if d.question]
    index = questions.index(KEY)

    page = client.get(f"/questions/{index}")

    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Make a clean copy of raw.extra?" in html
    assert "clean copy" in html

    answered = client.post("/answer", data={"key": KEY, "kind": "accept"})

    assert answered.status_code == 302
    models = {m.name: m for m in session.view().change.models}
    assert sorted(models) == ["paid", "stg_extra"]
    assert "{{ ref('stg_extra') }} AS x" in models["paid"].body
    assert client.get("/files").status_code == 200
