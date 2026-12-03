"""`dbtw convert` and `dbtw web <sql>` get the project from `dbt parse`.

A project that dbt cannot read stops the command with the setup text on
stderr and exit code 2, never a traceback, and nothing is written.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from tests.broken_yaml import BROKEN_YAML, SETTINGS_FILES
from tests.fake_dbt import PROJECTS, FakeDbt

from dbtw.cli.main import main
from dbtw.core import copy
from dbtw.core.dbtrun import Completed

SQL = Path(__file__).parents[2] / "fixtures" / "sql" / "etl_script.sql"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    destination = tmp_path / "checkout"
    shutil.copytree(PROJECTS / "jaffle_shop", destination)
    return destination


def test_convert_parses_the_project_with_dbt(
    tmp_path: Path, project: Path, fake_dbt: FakeDbt
) -> None:
    out = tmp_path / "out"

    assert main(["convert", str(SQL), "--project", str(project), "--out", str(out)]) == 0

    assert [call[1:] for call in fake_dbt.calls] == [["--version"], ["parse", "--target", "dev"]]
    assert (out / "models" / "staging" / "stg_daily_revenue.sql").is_file()


def test_convert_parse_failure_message(
    tmp_path: Path, project: Path, fake_dbt: FakeDbt, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_dbt.parse = Completed(2, "", "Compilation Error in model stg_orders\n  details")
    out = tmp_path / "out"

    code = main(["convert", str(SQL), "--project", str(project), "--out", str(out)])

    assert code == 2
    err = capsys.readouterr().err
    assert err == (
        f"{project}: {copy.text('setup.fail.parse')}\nCompilation Error in model stg_orders\n"
    )
    assert not out.exists()


def test_convert_shows_the_fusion_refusal(
    tmp_path: Path, project: Path, fake_dbt: FakeDbt, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_dbt.version = "dbt-fusion 2.0.0-preview.45\n"

    code = main(["convert", str(SQL), "--project", str(project), "--out", str(tmp_path / "o")])

    assert code == 2
    assert capsys.readouterr().err == (
        f"{project}: {copy.text('setup.fail.dbt_fusion', version='2.0.0-preview.45')}\n"
    )


def test_convert_shows_the_missing_dbt(
    tmp_path: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))

    code = main(["convert", str(SQL), "--project", str(project), "--out", str(tmp_path / "o")])

    assert code == 2
    assert capsys.readouterr().err == f"{project}: {copy.text('setup.fail.dbt_missing')}\n"


def test_convert_shows_the_missing_connection(
    tmp_path: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DBT_PROFILES_DIR", str(tmp_path / "no-profiles"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    code = main(["convert", str(SQL), "--project", str(project), "--out", str(tmp_path / "o")])

    assert code == 2
    assert capsys.readouterr().err == f"{project}: {copy.text('setup.fail.no_connection')}\n"


@pytest.mark.parametrize("broken", sorted(BROKEN_YAML))
@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_convert_shows_the_settings_file_it_cannot_read(
    tmp_path: Path,
    project: Path,
    fake_dbt: FakeDbt,
    capsys: pytest.CaptureFixture[str],
    name: str,
    broken: str,
) -> None:
    folder = project if name == "dbt_project.yml" else Path(os.environ["DBT_PROFILES_DIR"])
    path = folder / name
    path.write_bytes(BROKEN_YAML[broken])
    out = tmp_path / "out"

    code = main(["convert", str(SQL), "--project", str(project), "--out", str(out)])

    assert code == 2
    assert capsys.readouterr().err == (
        f"{project}: {copy.text('setup.fail.bad_file', path=str(path))}\n"
    )
    assert not out.exists()
    assert [call[1:] for call in fake_dbt.calls] == [["--version"]]


def test_web_with_sql_shows_the_parse_failure(
    tmp_path: Path,
    project: Path,
    fake_dbt: FakeDbt,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    served: list[object] = []
    monkeypatch.setattr("dbtw.web.app.serve", lambda *args, **kw: served.append(args))
    fake_dbt.parse = Completed(1, "Parsing Error\n  bad yaml", "")

    code = main(["web", str(SQL), "--project", str(project), "--no-browser"])

    assert code == 2
    assert capsys.readouterr().err == (
        f"{project}: {copy.text('setup.fail.parse')}\nParsing Error\n"
    )
    assert served == []
