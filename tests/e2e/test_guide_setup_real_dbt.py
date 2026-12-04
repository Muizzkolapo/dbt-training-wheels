"""The setup check against a real dbt project, with no fake runner.

Needs the `dbt` extra (`pip install -e ".[dbt]"`). The default run skips it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from dbtw.core.dbtrun import run_command
from dbtw.core.projectmap import chain_to_exposure, load_map
from dbtw.core.setup import run_setup, save_state_dir

pytestmark = pytest.mark.dbt

_GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
_IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com"]


def _git(project: Path, *args: str) -> None:
    subprocess.run(
        ["git", *_IDENTITY, *args],
        cwd=project,
        env={**os.environ, **_GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    )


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


def test_setup_is_ready_and_chain_ends_at_the_exposure(
    guide_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = guide_project
    (project / ".gitignore").write_text("target/\nlogs/\n*.duckdb\n", encoding="utf-8")
    _git(project, "init", "-b", "main")
    _git(project, "add", ".gitignore", "dbt_project.yml", "profiles.yml", "models", "seeds")
    _git(project, "commit", "-m", "start")

    monkeypatch.setenv("DBT_PROFILES_DIR", str(project))
    # The dbt that matches dbt-duckdb is the one beside this interpreter. Another
    # `dbt` (for example dbt Fusion) can come first on a developer's PATH.
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    _fill_sources(project)
    build = run_command(["dbt", "build", "--target", "prod"], project, 300)
    assert build.returncode == 0, build.stdout + build.stderr

    state = tmp_path / "state"
    state.mkdir()
    shutil.copyfile(project / "target" / "manifest.json", state / "manifest.json")
    # `_git` passes this env itself; `run_setup` and `save_state_dir` run git with os.environ.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    save_state_dir(project, state, run_command)

    # A target with a name that is not a production name, which writes to the
    # production schema: the parse with it names the tables of production.
    profiles = project / "profiles.yml"
    live = "    live:\n      type: duckdb\n      path: guide_shop.duckdb\n      schema: analytics\n"
    profiles.write_text(profiles.read_text(encoding="utf-8") + live, encoding="utf-8")
    refused = run_setup(project, "live", run_command, dict(os.environ))
    assert [(r.row, r.ok) for r in refused.results] == [(1, True), (2, True), (3, True), (4, False)]
    assert refused.results[-1].key == "setup.fail.writes_to_production"
    assert refused.results[-1].values["name"] == "live"
    assert refused.results[-1].values["relation"].startswith("guide_shop.analytics.")

    report = run_setup(project, "dev", run_command, dict(os.environ))

    assert report.ready, [(r.row, r.ok, r.message) for r in report.results]
    project_map = load_map(project, state / "manifest.json")
    chain = chain_to_exposure(project_map)
    assert chain[-1].name == "marketing_dashboard"
