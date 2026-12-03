"""The old walk shows the reuse card, and a held reuse answer can go stale.

The card is one more tier-2 question, so it renders through the existing
question screen. When the team deletes the model that an answer chose, the
next parse asks no reuse question. The held answer is then stale (Review
Focus 6): the walk names it, and the server does not fail.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.contexts import PROJECTS, edited_map
from tests.fake_dbt import FakeDbt
from tests.unit.web.page import read

from dbtw.web import Session, Source

# three_layers: stg_orders reads the source raw.orders and returns id,
# customer_id and amount. raw.customers has no source and no team model.
SCRIPT = (
    "CREATE TABLE order_totals AS "
    "WITH o AS (SELECT id, customer_id, amount FROM raw.orders) "
    "SELECT c.name, SUM(o.amount) AS total "
    "FROM o JOIN raw.customers AS c ON c.id = o.customer_id GROUP BY c.name"
)
KEY = "assemble.reuse.order_totals.raw.orders"


def test_a_held_reuse_answer_whose_team_model_is_gone_is_stale(
    tmp_path_factory: pytest.TempPathFactory, sql_script: Callable[[str], Path], fake_dbt: FakeDbt
) -> None:
    from dbtw.web.app import create_app

    project = tmp_path_factory.mktemp("proj") / "three_layers"
    shutil.copytree(PROJECTS / "three_layers", project)
    out = tmp_path_factory.mktemp("walk") / "dbtw-out"
    session = Session(project=project, sql=sql_script(SCRIPT))
    app = create_app(Source(project=project, out=out, session=session))
    app.testing = True
    client = app.test_client()
    questions = [d.key for d in session.view().change.decisions if d.question]

    page = client.get(f"/questions/{questions.index(KEY)}")
    assert page.status_code == 200
    assert "Use your team&#39;s stg_orders?" in page.get_data(as_text=True)

    answered = client.post("/answer", data={"key": KEY, "kind": "accept:stg_orders"})
    assert answered.status_code == 302
    (model,) = [m for m in session.view().change.models if m.name == "order_totals"]
    assert "{{ ref('stg_orders') }} AS o" in model.body

    (project / "models" / "staging" / "stg_orders.sql").unlink()
    fake_dbt.maps[project] = edited_map(
        project,
        "three_layers",
        models={
            "models/intermediate/int_orders_joined.sql": None,
            "models/marts/fct_orders.sql": None,
        },
        sources=[("models/staging/sources.yml", "raw", "orders")],
        reads={"fct_orders": ["int_orders_joined"]},
    )

    stranded = client.get("/")
    assert stranded.status_code == 409
    text = read(stranded.get_data(as_text=True)).text
    assert "Answers with no question" in text
    assert KEY in text

    assert client.post("/stale").status_code == 302
    assert session.answers == {}
    assert client.get("/").status_code == 200
