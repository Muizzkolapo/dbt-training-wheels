"""The dbt runner against a real dbt project, with defer and no fake runner.

Needs the `dbt` extra (`pip install -e ".[dbt]"`). The default run skips it.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from dbtw.core.dbtresults import read_run_results, results_signature, show_rows
from dbtw.core.dbtrun import DbtContext, run_command, run_dbt

pytestmark = pytest.mark.dbt


def _fill_sources(project: Path) -> None:
    """The fixture's sources have no data, so create the tables the models read."""
    import duckdb  # inside the function: the default run has no duckdb and skips this file

    con = duckdb.connect(str(project / "guide_shop.duckdb"))
    try:
        con.execute("create schema if not exists shop")
        con.execute("create table shop.customers (id integer, name varchar, country_code varchar)")
        con.execute("insert into shop.customers values (1, 'Ada', 'GB'), (2, 'Bo', 'NL')")
        con.execute(
            "create table shop.orders "
            "(id integer, customer_id integer, ordered_at timestamp, amount double)"
        )
        con.execute(
            "insert into shop.orders values "
            "(10, 1, '2026-01-02 10:00:00', 12.5), (11, 2, '2026-01-03 11:00:00', 7.0)"
        )
    finally:
        con.close()


def _tables(project: Path, schema: str) -> set[str]:
    import duckdb

    con = duckdb.connect(str(project / "guide_shop.duckdb"), read_only=True)
    try:
        rows = con.execute(
            "select table_name from information_schema.tables where table_schema = ?", [schema]
        ).fetchall()
    finally:
        con.close()
    return {row[0] for row in rows}


def test_dev_build_of_one_model_defers_its_parents_to_prod(
    guide_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = guide_project
    monkeypatch.setenv("DBT_PROFILES_DIR", str(project))
    # The dbt that matches dbt-duckdb is the one beside this interpreter. Another
    # `dbt` (for example dbt Fusion) can come first on a developer's PATH.
    bin_dir = Path(sys.executable).parent
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    _fill_sources(project)
    build = run_command([str(bin_dir / "dbt"), "build", "--target", "prod"], project, 300)
    assert build.returncode == 0, build.stdout + build.stderr

    state = tmp_path / "state"
    state.mkdir()
    shutil.copyfile(project / "target" / "manifest.json", state / "manifest.json")
    ctx = DbtContext(bin_dir / "dbt", project, "dev", state)

    earlier = results_signature(project)
    done = run_dbt(ctx, "build", "--select", "fct_orders", run=run_command, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr

    results = read_run_results(project, earlier=earlier)
    assert results.ok
    assert [n.name for n in results.nodes if n.kind == "model"] == ["fct_orders"]
    assert results.built == 1
    assert results.passed >= 1
    # The parents resolve to prod through defer, so dev holds only the one model.
    assert _tables(project, "dbt_dana") == {"fct_orders"}

    rows = show_rows(ctx, "select count(*) as n from {{ ref('fct_orders') }}", 1, run_command)
    assert len(rows) == 1
    assert rows[0]["n"] == 2
