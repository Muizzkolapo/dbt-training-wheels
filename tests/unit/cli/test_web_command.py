"""`dbtw web` — the refusals that happen before anything is served, and what
reaches the server when nothing refuses.

The guide runs its own setup check, so the command refuses only what no page
can fix: an install without the web extra, no dbt project at all, a SQL_PATH
that is a folder or not UTF-8 text, and a --dialect that sqlglot does not know. Each is a
usage error (`_USAGE_ERRORS`): exit code 2, the message on stderr.

Every test runs against a *copy* of the fixture project rather than the
fixture itself. This command writes nothing, and one of these tests is what
says so.
"""

from __future__ import annotations

import shutil
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from tests.fake_dbt import parsed

from dbtw.cli import main as cli_main
from dbtw.cli.main import main
from dbtw.core import copy


@dataclass
class Served:
    """What `dbtw web` handed the server, instead of running one.

    `dbtw.web.app.serve` blocks until the user stops it, so every test here
    replaces it. The replacement is installed by an autouse fixture rather
    than per test: a test that forgot it would not fail, it would hang, and a
    suite that hangs says nothing about what it was checking.
    """

    calls: list[tuple[str, int, bool]]
    # The address that the browser opens, one for each call.
    paths: list[str]

    @property
    def once(self) -> tuple[str, int, bool]:
        (call,) = self.calls
        return call


@pytest.fixture(autouse=True)
def served(monkeypatch: pytest.MonkeyPatch) -> Served:
    record = Served(calls=[], paths=[])

    def spy(app: object, host: str, port: int, open_browser: bool, path: str = "/") -> None:
        assert app is not None
        record.calls.append((host, port, open_browser))
        record.paths.append(path)

    monkeypatch.setattr("dbtw.web.app.serve", spy)
    # Port 5000 can be in use on the computer that runs the tests. The tests
    # of a port in use say so with `busy`.
    monkeypatch.setattr("dbtw.cli.main._port_in_use", lambda port: False)
    return record


# Read before the autouse fixture `served` replaces it.
_REAL_PORT_IN_USE = cli_main._port_in_use

FIXTURE = Path(__file__).parents[2] / "fixtures" / "projects" / "jaffle_shop"

ONE_APPEND = "INSERT INTO revenue_events SELECT order_id, amount FROM stg_orders;\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A copy of the fixture project in a directory *not* named after it.

    The declared name in `dbt_project.yml` is `jaffle_shop`; the directory is
    not. Copied to `<tmp>/jaffle_shop`, a test asserting the reported name
    cannot tell it from the path or from the directory's basename, because all
    three read the same.
    """
    destination = tmp_path / "checkout"
    shutil.copytree(FIXTURE, destination)
    return parsed(destination)


def _sql(tmp_path: Path, text: str = ONE_APPEND) -> Path:
    path = tmp_path / "in.sql"
    path.write_text(text, encoding="utf-8")
    return path


def _no_flask(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `import flask` fail the way an uninstalled extra makes it fail.

    A None in sys.modules is the documented way to block an import; it raises
    ModuleNotFoundError, which is what a genuinely absent package raises too.
    A Flask that is present but cannot be imported raises the wider
    ImportError instead, and has its own test below.
    """
    monkeypatch.setitem(sys.modules, "flask", None)


def _snapshot(root: Path) -> dict[str, bytes | None]:
    """Every path under `root` and, for files, what is in it."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def test_web_with_a_project_and_no_sql_opens_the_guide(
    capsys: pytest.CaptureFixture[str], project: Path, served: Served
) -> None:
    assert main(["web", "--project", str(project), "--no-browser"]) == 0
    assert served.paths == ["/guide/"]
    assert capsys.readouterr().out == f"{project}: the guide opens in the browser.\n"


def test_web_inside_a_dbt_project_opens_the_guide_there(
    project: Path, served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(project)
    assert main(["web", "--no-browser"]) == 0
    assert served.paths == ["/guide/"]


def test_web_outside_a_dbt_project_with_no_project_is_refused(
    tmp_path: Path,
    served: Served,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["web", "--no-browser"]) == 2
    assert served.calls == []
    assert capsys.readouterr().err == copy.text("cli.web.no_project") + "\n"


def test_web_with_a_sql_file_and_no_project_outside_one_is_refused(
    tmp_path: Path,
    served: Served,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A SQL_PATH does not make a project: the guide needs one."""
    monkeypatch.chdir(tmp_path)
    assert main(["web", str(_sql(tmp_path)), "--no-browser"]) == 2
    assert served.calls == []
    assert capsys.readouterr().err == copy.text("cli.web.no_project") + "\n"


def test_web_with_a_sql_file_opens_the_paste_page_of_the_guide(
    tmp_path: Path, project: Path, served: Served
) -> None:
    assert main(["web", str(_sql(tmp_path)), "--project", str(project), "--no-browser"]) == 0
    assert served.paths == ["/guide/add/paste"]


def test_web_with_a_sql_file_inside_a_project_opens_the_paste_page(
    tmp_path: Path, project: Path, served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = _sql(tmp_path)
    monkeypatch.chdir(project)
    assert main(["web", str(sql), "--no-browser"]) == 0
    assert served.paths == ["/guide/add/paste"]


def test_web_refuses_a_sql_folder(
    tmp_path: Path, project: Path, served: Served, capsys: pytest.CaptureFixture[str]
) -> None:
    """One paste box takes one file."""
    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "in.sql").write_text(ONE_APPEND, encoding="utf-8")
    assert main(["web", str(folder), "--project", str(project), "--no-browser"]) == 2
    assert served.calls == []
    assert capsys.readouterr().err == copy.text("cli.web.sql_folder", path=str(folder)) + "\n"


def test_web_refuses_a_missing_sql_file(
    tmp_path: Path, project: Path, served: Served, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "nothing.sql"
    assert main(["web", str(missing), "--project", str(project)]) == 2
    assert served.calls == []
    assert str(missing) in capsys.readouterr().err


@pytest.mark.parametrize(
    "data",
    [ONE_APPEND.encode("utf-16"), b"SELECT 'caf\xe9' AS a;\n"],
    ids=["utf16_export", "latin1"],
)
def test_web_refuses_a_sql_file_that_is_not_utf8(
    tmp_path: Path,
    project: Path,
    served: Served,
    capsys: pytest.CaptureFixture[str],
    data: bytes,
) -> None:
    """A UTF-16 export of a SQL tool, or a file in an old code page: the paste
    box takes UTF-8 text. `ingest` skips such a file with a warning; here the
    one file is the whole input, so the command stops and says what to do."""
    bad = tmp_path / "bad.sql"
    bad.write_bytes(data)
    assert main(["web", str(bad), "--project", str(project), "--no-browser"]) == 2
    assert served.calls == []
    assert capsys.readouterr().err == copy.text("cli.web.sql_not_utf8", path=str(bad)) + "\n"


def test_web_refuses_an_unknown_dialect(
    tmp_path: Path, project: Path, served: Served, capsys: pytest.CaptureFixture[str]
) -> None:
    """No page can change --dialect, so the command refuses it, with or without SQL."""
    for argv in (
        ["web", str(_sql(tmp_path)), "--project", str(project), "--dialect", "sqlserver"],
        ["web", "--project", str(project), "--dialect", "sqlserver"],
    ):
        assert main(argv) == 2
        assert "sqlserver" in capsys.readouterr().err
    assert served.calls == []


def test_web_serves_the_guide_with_the_dialect_it_was_given(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    states: list[object] = []

    def spy(app: object, host: str, port: int, open_browser: bool, path: str = "/") -> None:
        states.append(app.config["dbtw_guide"])  # type: ignore[attr-defined]

    monkeypatch.setattr("dbtw.web.app.serve", spy)
    assert main(["web", "--project", str(project), "--dialect", "tsql", "--no-remember"]) == 0
    from dbtw.web.guide import GuideState

    (state,) = states
    assert isinstance(state, GuideState)
    assert (state.project, state.dialect, state.remember) == (project, "tsql", False)


@pytest.mark.parametrize("removed", [["--out", "x"], ["--mode", "direct"], ["--elsewhere", "x"]])
def test_the_options_of_the_removed_walk_are_refused_by_the_parser(
    project: Path, served: Served, removed: list[str]
) -> None:
    with pytest.raises(SystemExit, match="2"):
        main(["web", "--project", str(project), *removed])
    assert served.calls == []


def test_web_serves_on_the_default_port_and_opens_a_browser(project: Path, served: Served) -> None:
    assert main(["web", "--project", str(project)]) == 0
    assert served.once == ("127.0.0.1", 5000, True)


def test_web_serves_on_the_port_it_was_given(project: Path, served: Served) -> None:
    assert main(["web", "--project", str(project), "--port", "8123"]) == 0
    assert served.once == ("127.0.0.1", 8123, True)


def test_a_default_port_in_use_moves_the_guide_to_a_free_port(
    project: Path,
    served: Served,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """On macOS, AirPlay Receiver keeps port 5000 (issue #70)."""
    monkeypatch.setattr("dbtw.cli.main._port_in_use", lambda port: port == 5000)
    assert main(["web", "--project", str(project)]) == 0
    assert served.once == ("127.0.0.1", 0, True)
    assert copy.text("cli.web.port_moved", port="5000") in capsys.readouterr().err


def test_a_given_port_in_use_is_refused_with_another_port(
    project: Path,
    served: Served,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("dbtw.cli.main._port_in_use", lambda port: port == 8123)
    assert main(["web", "--project", str(project), "--port", "8123"]) == 2
    assert served.calls == []
    err = capsys.readouterr().err
    assert copy.text("cli.web.port_in_use", port="8123", free="8124") in err
    assert "dbtw web --port 8124" in err


def test_port_in_use_reads_a_real_listener() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert _REAL_PORT_IN_USE(port)
    assert not _REAL_PORT_IN_USE(port)


def test_no_browser_leaves_the_browser_alone(project: Path, served: Served) -> None:
    assert main(["web", "--project", str(project), "--no-browser"]) == 0
    assert served.once == ("127.0.0.1", 5000, False)


def test_a_port_that_is_not_a_number_is_refused_by_the_parser(
    project: Path, served: Served
) -> None:
    with pytest.raises(SystemExit, match="2"):
        main(["web", "--project", str(project), "--port", "http"])
    assert served.calls == []


def test_web_refuses_without_the_extra_and_names_it(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_flask(monkeypatch)
    assert main(["web", str(_sql(tmp_path)), "--project", str(project)]) == 2
    err = capsys.readouterr().err
    assert "pip install 'dbt-training-wheels[web]'" in err
    assert "Flask" in err


def test_a_flask_that_cannot_be_imported_is_refused_the_same_way(
    tmp_path: Path,
    project: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Installed but broken — a Flask whose own imports fail raises
    ImportError rather than ModuleNotFoundError. The original error travels
    in the message so a broken install is not reported as a missing one.
    """
    packages = tmp_path / "packages"
    packages.mkdir()
    (packages / "flask.py").write_text(
        "raise ImportError('cannot import name Markup from werkzeug')\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(packages))
    monkeypatch.delitem(sys.modules, "flask", raising=False)

    assert main(["web", str(_sql(tmp_path)), "--project", str(project)]) == 2
    err = capsys.readouterr().err
    assert "pip install 'dbt-training-wheels[web]'" in err
    assert "cannot import name Markup from werkzeug" in err


def test_the_missing_extra_is_refused_before_the_project_is_looked_for(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both wrong at once. No argument makes the command work without the
    extra, so that is the refusal the user gets first."""
    _no_flask(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert main(["web"]) == 2
    err = capsys.readouterr().err
    assert "pip install 'dbt-training-wheels[web]'" in err
    assert copy.text("cli.web.no_project") not in err


def test_web_expands_a_home_relative_project_path(
    tmp_path: Path, served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    shutil.copytree(FIXTURE, home / "proj")
    monkeypatch.setenv("HOME", str(home))
    states: list[object] = []
    monkeypatch.setattr(
        "dbtw.web.app.serve",
        lambda app, *args, **kw: states.append(app.config["dbtw_guide"].project),
    )
    assert main(["web", "--project", "~/proj"]) == 0
    assert states == [home / "proj"]


def test_web_writes_nothing(tmp_path: Path, project: Path) -> None:
    """Starting the guide writes nothing; each file is written only after its
    review on a page."""
    before = _snapshot(project)

    assert main(["web", str(_sql(tmp_path)), "--project", str(project)]) == 0

    assert _snapshot(project) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["checkout", "in.sql"]
