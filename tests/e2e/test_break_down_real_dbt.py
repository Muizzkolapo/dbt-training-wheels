"""The break-down cards, accepted, against a real dbt project with defer.

Needs the `dbt` extra (`pip install -e ".[dbt]"`). The default run skips it.

One script on `guide_shop` has all four break-down cards: a CTE over a raw
table that the team's clean-up model already cleans (reuse), a `VALUES` list
(seed), a raw table that no team model cleans (clean copy) and the key of the
model (Yes). The test accepts each card and emits into a copy of the project.
It then builds the new model in dev, with defer to prod, and checks the
result against the old SQL that it runs straight in DuckDB.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from tests.contexts import context_at
from tests.e2e.test_guide_run_real_dbt import _fill_sources

from dbtw.core.assemble import ProjectChange, assemble
from dbtw.core.dbtresults import read_run_results, results_signature, show_rows
from dbtw.core.dbtrun import DbtContext, run_command, run_dbt
from dbtw.core.emit import emit
from dbtw.core.ingest import classify_statements, ingest
from dbtw.core.passes import Answer, answer_for, run_passes

pytestmark = pytest.mark.dbt

# The team's clean-up model of shop.orders is stg_shop__orders. It returns
# customer_id, ordered_at and amount, so the step `o` can read it.
BODY = """\
WITH o AS (
    SELECT customer_id, ordered_at, amount FROM shop.orders
),
segments (customer_id, segment) AS (
    VALUES (1, 'vip'), (2, 'new'), (3, 'lapsed')
),
i AS (
    SELECT order_id, sku FROM shop.order_items
)
SELECT
    o.customer_id,
    s.segment,
    SUM(o.amount) AS total,
    COUNT(i.sku) AS items
FROM o
JOIN segments AS s ON s.customer_id = o.customer_id
LEFT JOIN i ON i.order_id = o.customer_id
GROUP BY o.customer_id, s.segment
"""
SCRIPT = f"CREATE TABLE segment_totals AS\n{BODY};\n"
VALUES = [(1, "vip"), (2, "new"), (3, "lapsed")]


def _add_raw_data(project: Path) -> None:
    """Rows for the join, on top of the fixture's two customers and two orders."""
    import duckdb

    con = duckdb.connect(str(project / "guide_shop.duckdb"))
    try:
        con.execute("insert into shop.orders values (12, 1, '2026-01-04 09:00:00', 30.0)")
        con.execute("create table shop.order_items (order_id integer, sku varchar)")
        con.execute("insert into shop.order_items values (1, 'a'), (2, 'c'), (9, 'z')")
    finally:
        con.close()


# The key of the clean copy of order items. Its card proposes no key (one
# order has many items), so the person names it with "Change it".
ITEM_KEY = ("order_id", "sku")


def _accept_every_card(script: Path, project: Path) -> tuple[ProjectChange, dict[str, Answer]]:
    """Accept each card of the four kinds, run again, and stop when no new card shows.

    A key card with no proposal is answered "Change it" with `ITEM_KEY`.
    """
    ctx = context_at(project, "guide_shop")
    ingested = ingest(script, None)
    state = run_passes(classify_statements(ingested), ingested.dialect)
    answers: dict[str, Answer] = {}
    for _ in range(10):
        change = assemble(state, ctx, answers=answers)
        new: dict[str, Answer] = {}
        for card in change.decisions:
            if card.tier != 2 or not card.question or card.key in answers:
                continue
            ids = [option.answer_id for option in card.options]
            wanted = next(
                (i for i in ids if i in ("accept",) or i.startswith(("accept:", "key_yes:"))),
                None,
            )
            if wanted is not None:
                new[card.key] = answer_for(card, wanted)
            elif ids == ["key_change", "key_unknown"]:
                new[card.key] = answer_for(card, "key_change", ITEM_KEY)
        if not new:
            return change, answers
        answers.update(new)
    raise AssertionError("the cards did not settle")


def test_accepted_break_down_cards_build_in_dev_and_match_the_old_sql(
    guide_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import duckdb

    project = guide_project
    monkeypatch.setenv("DBT_PROFILES_DIR", str(project))
    bin_dir = Path(sys.executable).parent
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    dbt = bin_dir / "dbt"
    _fill_sources(project)
    _add_raw_data(project)

    # Prod is built from the project as the team has it, before the script is converted.
    build = run_command([str(dbt), "build", "--target", "prod"], project, 300)
    assert build.returncode == 0, build.stdout + build.stderr
    state = tmp_path / "state"
    state.mkdir()
    shutil.copyfile(project / "target" / "manifest.json", state / "manifest.json")

    # The old SQL, run straight in DuckDB, is the truth that the model must match.
    con = duckdb.connect(str(project / "guide_shop.duckdb"), read_only=True)
    try:
        old_rows = sorted(con.execute(BODY).fetchall())
    finally:
        con.close()
    # Customer 3 has no order, so the inner join drops the third segment.
    assert len(old_rows) == 2

    script = tmp_path / "segment_totals.sql"
    script.write_text(SCRIPT, encoding="utf-8")
    change, answers = _accept_every_card(script, project)
    kinds = sorted(key.split(".")[1] for key in answers)
    # The accepted clean copy is a model, and it asks its own key card.
    assert kinds == ["clean_copy", "key", "key", "reuse", "seed"]
    assert "assemble.key.segment_totals" in answers
    assert "assemble.key.stg_shop__order_items" in answers
    # The tool refuses to write inside the project. The reader copies the files in.
    written = tmp_path / "written"
    emit(change, context_at(project, "guide_shop"), written, sql_path=script, remember=False)
    copied = [
        path.relative_to(written)
        for path in sorted(written.rglob("*"))
        if path.is_file() and path.name not in ("CONVERSION_REPORT.md", ".dbtw-written.json")
    ]
    for relative in copied:
        (project / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(written / relative, project / relative)
    assert any(path.suffix == ".csv" for path in copied)
    assert any(path.parts[0] == "tests" for path in copied)

    ctx = DbtContext(dbt, project, "dev", state)
    seed = run_command(
        [str(dbt), "seed", "--select", change.seeds[0].name, "--target", "dev"], project, 300
    )
    assert seed.returncode == 0, seed.stdout + seed.stderr

    earlier = results_signature(project)
    done = run_dbt(
        ctx,
        "build",
        "--select",
        "segment_totals",
        "stg_shop__order_items",
        run=run_command,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    results = read_run_results(project, earlier=earlier)
    assert results.ok

    # The seed holds the values of the VALUES list.
    seed_rows = show_rows(
        ctx,
        f"select * from {{{{ ref('{change.seeds[0].name}') }}}} order by 1",
        10,
        run_command,
    )
    assert [tuple(row.values()) for row in seed_rows] == VALUES

    # The new sources file adds order_items to the team's source shop, and
    # dbt reads the two files as one source with three tables (finding 15).
    sources_file = (project / "models/staging/shop/sources.yml").read_text(encoding="utf-8")
    assert sources_file.startswith("# The team declares the source shop in ")
    manifest = json.loads((project / "target" / "manifest.json").read_text(encoding="utf-8"))
    shop_tables = sorted(
        node["name"] for node in manifest["sources"].values() if node["source_name"] == "shop"
    )
    assert shop_tables == ["customers", "order_items", "orders"]
    # dbt reads the description of each new model and seed (finding 9).
    described = {
        node["name"]: node["description"]
        for node in manifest["nodes"].values()
        if node["name"] in ("segment_totals", "stg_shop__order_items", change.seeds[0].name)
        and node["resource_type"] in ("model", "seed")
    }
    assert described == {
        "segment_totals": "One row for each customer_id, segment.",
        "stg_shop__order_items": (
            "A clean copy of the raw table shop.order_items. One row for each order_id, sku."
        ),
        change.seeds[0].name: "The fixed list segments from the SQL of segment_totals.",
    }

    # The key test ran and passed.
    key_tests = [n for n in results.nodes if n.kind == "test" and "segment_totals" in n.name]
    assert key_tests, [n.name for n in results.nodes]
    assert all(n.status == "pass" for n in key_tests)

    # The model has the rows of the old SQL.
    con = duckdb.connect(str(project / "guide_shop.duckdb"), read_only=True)
    try:
        new_rows = sorted(con.execute("select * from dbt_dana.segment_totals").fetchall())
    finally:
        con.close()
    assert new_rows == old_rows
