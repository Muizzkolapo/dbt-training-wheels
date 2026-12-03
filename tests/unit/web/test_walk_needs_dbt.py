"""The old walk gets each project from `dbt parse` (`load_context`).

A project that dbt cannot read is refused on the entry screen with the setup
text, as every other project refusal is (code 400). That holds when the walk
starts and when the project breaks during the walk. It is never a server
error (500), and no other project is skipped in silence.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from flask.testing import FlaskClient
from tests.broken_yaml import BROKEN_YAML, SETTINGS_FILES
from tests.fake_dbt import PROJECTS, FakeDbt
from tests.unit.web.conftest import Walk
from tests.unit.web.helpers import ONE_APPEND
from tests.unit.web.page import read

from dbtw.core import copy
from dbtw.core.dbtrun import Completed
from dbtw.web import Source

BROKEN = Completed(2, "", "Compilation Error in model stg_orders (models/staging/stg_orders.sql)")


def _client(out_dir: Path) -> tuple[FlaskClient, Source]:
    from dbtw.web.app import create_app

    source = Source(out=out_dir)
    app = create_app(source)
    app.testing = True
    return app.test_client(), source


def test_the_walk_starts_with_a_fake_dbt_parse(
    project_dir: Path, out_dir: Path, fake_dbt: FakeDbt
) -> None:
    client, source = _client(out_dir)

    started = client.post(
        "/source", data={"project": str(project_dir), "pasted": ONE_APPEND, "name": "pasted"}
    )

    assert started.status_code == 302
    assert source.session is not None
    assert ["parse", "--target", "dev"] in [call[1:] for call in fake_dbt.calls]
    page = client.get("/project").get_data(as_text=True)
    assert "jaffle_shop" in page


def test_a_project_dbt_cannot_parse_is_refused_on_the_entry_screen(
    project_dir: Path, out_dir: Path, fake_dbt: FakeDbt
) -> None:
    fake_dbt.parse = BROKEN
    client, source = _client(out_dir)

    refused = client.post(
        "/source", data={"project": str(project_dir), "pasted": ONE_APPEND, "name": "pasted"}
    )

    assert refused.status_code == 400
    assert source.session is None
    engine = " ".join(read(refused.get_data(as_text=True)).engine)
    assert copy.text("setup.fail.parse") in engine
    assert "Compilation Error in model stg_orders" in engine
    assert str(project_dir) in engine


def test_an_other_project_dbt_cannot_read_is_refused_and_named(
    project_dir: Path, out_dir: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    shutil.copytree(PROJECTS / "core_platform", other)
    (other / "dbt_project.yml").unlink()
    client, source = _client(out_dir)

    refused = client.post(
        "/source",
        data={
            "project": str(project_dir),
            "elsewhere": str(other),
            "pasted": ONE_APPEND,
            "name": "pasted",
        },
    )

    assert refused.status_code == 400
    assert source.session is None
    html = refused.get_data(as_text=True)
    engine = " ".join(read(html).engine)
    assert f"{other}: {copy.text('setup.fail.no_project')}" in engine
    # Under the label of the box it came from.
    assert '<span class="tag">Other dbt projects:</span>' in html


def test_a_project_that_breaks_during_the_walk_shows_the_setup_text_not_a_500(
    walk: Walk, sql_script: Callable[[str], Path], project_dir: Path, fake_dbt: FakeDbt
) -> None:
    _app, client, _session = walk(sql_script(ONE_APPEND))
    assert client.get("/project").status_code == 200

    fake_dbt.parse = BROKEN
    for page in ("/project", "/files", "/"):
        broken = client.get(page)

        assert broken.status_code == 400, page
        engine = " ".join(read(broken.get_data(as_text=True)).engine)
        assert copy.text("setup.fail.parse") in engine, page
        assert "Compilation Error in model stg_orders" in engine, page


def test_a_profile_that_goes_away_during_the_walk_shows_the_setup_text(
    walk: Walk,
    sql_script: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _app, client, _session = walk(sql_script(ONE_APPEND))
    assert client.get("/project").status_code == 200

    monkeypatch.setenv("DBT_PROFILES_DIR", str(tmp_path / "gone"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    broken = client.post("/write")

    assert broken.status_code == 400
    engine = " ".join(read(broken.get_data(as_text=True)).engine)
    assert copy.text("setup.fail.no_connection") in engine


def _settings_file(project: Path, name: str) -> Path:
    folder = project if name == "dbt_project.yml" else Path(os.environ["DBT_PROFILES_DIR"])
    return folder / name


@pytest.mark.parametrize("broken", sorted(BROKEN_YAML))
@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_a_settings_file_the_tool_cannot_read_is_refused_on_the_entry_screen(
    project_dir: Path, out_dir: Path, fake_dbt: FakeDbt, name: str, broken: str
) -> None:
    path = _settings_file(project_dir, name)
    path.write_bytes(BROKEN_YAML[broken])
    client, source = _client(out_dir)

    refused = client.post(
        "/source", data={"project": str(project_dir), "pasted": ONE_APPEND, "name": "pasted"}
    )

    assert refused.status_code == 400
    assert source.session is None
    engine = " ".join(read(refused.get_data(as_text=True)).engine)
    assert f"{project_dir}: {copy.text('setup.fail.bad_file', path=str(path))}" in engine


@pytest.mark.parametrize("broken", sorted(BROKEN_YAML))
@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_a_settings_file_that_breaks_during_the_walk_shows_the_setup_text_not_a_500(
    walk: Walk,
    sql_script: Callable[[str], Path],
    project_dir: Path,
    fake_dbt: FakeDbt,
    name: str,
    broken: str,
) -> None:
    _app, client, _session = walk(sql_script(ONE_APPEND))
    assert client.get("/project").status_code == 200

    path = _settings_file(project_dir, name)
    path.write_bytes(BROKEN_YAML[broken])
    for page in ("/project", "/files", "/"):
        broken_page = client.get(page)

        assert broken_page.status_code == 400, page
        engine = " ".join(read(broken_page.get_data(as_text=True)).engine)
        assert copy.text("setup.fail.bad_file", path=str(path)) in engine, page
