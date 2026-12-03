"""The old walk shows a seed card on its question screen, and writes the seed."""

from __future__ import annotations

import shutil
from pathlib import Path

from dbtw.web import Session, Source

FIXTURES = Path(__file__).parents[2] / "fixtures" / "projects"

SQL = (
    "INSERT INTO order_report "
    "WITH status_names(code, label) AS (VALUES (1, 'Placed'), (2, 'Shipped')) "
    "SELECT o.order_id, s.label FROM raw.orders AS o "
    "LEFT JOIN status_names AS s ON s.code = o.status;\n"
)


def test_the_seed_card_renders_and_an_accepted_seed_is_written(tmp_path: Path) -> None:
    from dbtw.web.app import create_app

    project = tmp_path / "proj" / "jaffle_shop"
    shutil.copytree(FIXTURES / "jaffle_shop", project)
    sql = tmp_path / "sql" / "in.sql"
    sql.parent.mkdir()
    sql.write_text(SQL, encoding="utf-8")
    out = tmp_path / "out" / "o"
    session = Session(project=project, sql=sql)
    app = create_app(Source(out=out, project=project, session=session))
    app.testing = True
    client = app.test_client()

    questions = session.view().questions
    index, key = next(
        (i, d.key) for i, d in enumerate(questions) if d.key.startswith("assemble.seed.")
    )
    screen = client.get(f"/questions/{index}")
    assert screen.status_code == 200
    page = screen.get_data(as_text=True)
    assert "status_names" in page and "make it a seed" in page

    assert client.post("/answer", data={"key": key, "kind": "accept"}).status_code == 302
    assert client.get(f"/questions/{index}").status_code == 200
    assert client.post("/write", follow_redirects=True).status_code == 200

    csv_file = out / "seeds" / "order_report_status_names.csv"
    assert csv_file.read_text(encoding="utf-8") == "code,label\n1,Placed\n2,Shipped\n"
    model = next((out / "models").rglob("*order_report.sql"))
    assert "{{ ref('order_report_status_names') }}" in model.read_text(encoding="utf-8")
