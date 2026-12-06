from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from tests.broken_yaml import BROKEN_YAML, SETTINGS_FILES
from tests.prod_state import production_manifest

from dbtw.core import copy
from dbtw.core.dbtrun import DEFAULT_TIMEOUT, CommandTimeoutError, Completed, run_command
from dbtw.core.setup import (
    NotAGitRepositoryError,
    StateWriteError,
    error_detail,
    run_setup,
    save_state_dir,
    settings_path,
)

V99 = "https://schemas.getdbt.com/dbt/manifest/v99.json"
VERSION_OUT = "Core:\n  - installed: 1.8.2\n  - latest:    1.9.0\n"


class FakeRunner:
    def __init__(
        self,
        project: Path,
        manifest: Path,
        *,
        repo: Path | None = None,
        parse: Completed | None = None,
        debug: Completed | None = None,
        timeout_on: str | None = None,
    ) -> None:
        self.project = project
        self.manifest = manifest
        self.repo = project if repo is None else repo
        self.parse = parse or Completed(0, "ok", "")
        self.debug = debug or Completed(0, "ok", "")
        self.timeout_on = timeout_on
        self.calls: list[tuple[str, ...]] = []
        self.timeouts: list[float] = []

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        cmd = tuple(args)
        self.calls.append(cmd)
        self.timeouts.append(timeout)
        if self.timeout_on is not None and self.timeout_on in cmd:
            raise CommandTimeoutError(minutes="10")
        if cmd[:2] == ("git", "rev-parse"):
            return Completed(0, f"{self.repo}\n", "")
        if cmd[1:] == ("--version",):
            return Completed(0, VERSION_OUT, "")
        if cmd[1] == "debug":
            return self.debug
        if cmd[1] == "parse":
            if self.parse.returncode == 0:
                target_dir = self.project / "target"
                target_dir.mkdir(exist_ok=True)
                shutil.copyfile(self.manifest, target_dir / "manifest.json")
            return self.parse
        raise AssertionError(f"unexpected command {cmd}")


def _write_settings(project: Path, folder: Path) -> None:
    path = settings_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"state_dir": str(folder)}))


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def state_dir(tmp_path: Path, guide_project: Path, guide_manifest: Path) -> Path:
    folder = tmp_path / "ci-state"
    production_manifest(guide_manifest, folder / "manifest.json")
    _write_settings(guide_project, folder)
    return folder


@pytest.fixture
def with_dbt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    fake = tmp_path / "bin" / "dbt"
    fake.parent.mkdir()
    fake.write_text("")
    monkeypatch.setattr("dbtw.core.setup.find_dbt", lambda project: fake)
    return fake


def test_a_production_map_with_no_table_passes_with_a_word(
    guide_project, guide_manifest, state_dir, with_dbt
):
    """Group 2 walk (issue #98): row 7 took a map with 0 tables and said nothing."""
    manifest = state_dir / "manifest.json"
    data = json.loads(manifest.read_text())
    data["nodes"] = {}
    manifest.write_text(json.dumps(data))
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert report.ready
    assert report.results[6].key == "setup.ok.7.empty"
    assert report.results[6].message == copy.text("setup.ok.7.empty", folder=str(state_dir))


def test_all_rows_pass_with_fixture(guide_project, guide_manifest, state_dir, with_dbt):
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert report.ready
    assert [r.row for r in report.results] == [1, 2, 3, 4, 5, 6, 7]
    assert report.target is not None and report.target.name == "dev"
    assert report.results[0].message == copy.text("setup.ok.1", version="1.8.2")
    assert (report.results[0].key, dict(report.results[0].values)) == (
        "setup.ok.1",
        {"version": "1.8.2"},
    )
    assert (report.results[2].key, dict(report.results[2].values)) == (
        "setup.ok.3",
        {"target": "dev", "schema": "dbt_dana"},
    )
    assert report.results[2].message == copy.text("setup.ok.3", target="dev", schema="dbt_dana")
    assert report.results[4].message == copy.text(
        "setup.ok.5", count=report.results[4].message.split()[2]
    )
    assert report.results[6].message == copy.text("setup.ok.7", folder=str(state_dir))
    assert set(run.timeouts) == {DEFAULT_TIMEOUT}
    assert [c[1] for c in run.calls if c[0] != "git"] == ["--version", "debug", "parse"]
    assert (str(with_dbt), "debug", "--target", "dev") in run.calls


def test_model_count_counts_models_only(guide_project, guide_manifest, state_dir, with_dbt):
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    count = report.results[4].message.split()[2]
    from dbtw.core.projectmap import load_map

    expected = sum(
        1 for n in load_map(guide_project, guide_manifest).nodes.values() if n.kind == "model"
    )
    assert count == str(expected)


def test_missing_dbt_fails_row_1(guide_project, guide_manifest, monkeypatch):
    monkeypatch.setattr("dbtw.core.setup.find_dbt", lambda project: None)
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {})
    assert not report.ready
    assert len(report.results) == 1
    assert report.results[0].message == copy.text("setup.fail.dbt_missing")
    assert run.calls == []


def test_version_command_failure_fails_row_1(guide_project, guide_manifest, with_dbt):
    class Failing(FakeRunner):
        def __call__(self, args, cwd, timeout):
            if tuple(args)[1:] == ("--version",):
                return Completed(1, "", "boom")
            return super().__call__(args, cwd, timeout)

    report = run_setup(guide_project, None, Failing(guide_project, guide_manifest), {})
    assert len(report.results) == 1 and not report.results[0].ok
    assert report.results[0].message == copy.text("setup.fail.dbt_missing")


class _VersionSays(FakeRunner):
    """A fake whose `dbt --version` prints `out`."""

    def __init__(self, project: Path, manifest: Path, out: str) -> None:
        super().__init__(project, manifest)
        self.out = out

    def __call__(self, args, cwd, timeout):
        if tuple(args)[1:] == ("--version",):
            self.calls.append(tuple(args))
            return Completed(0, self.out, "")
        return super().__call__(args, cwd, timeout)


@pytest.mark.parametrize(
    "out",
    ["dbt-fusion 2.0.0-preview.86\n", "\n  DBT-Fusion 2.0.0-preview.86\n"],
)
def test_dbt_fusion_fails_row_1(guide_project, guide_manifest, with_dbt, out):
    run = _VersionSays(guide_project, guide_manifest, out)
    report = run_setup(guide_project, None, run, {})
    assert not report.ready
    assert len(report.results) == 1
    (row,) = report.results
    assert (row.row, row.ok, row.key) == (1, False, "setup.fail.dbt_fusion")
    assert dict(row.values) == {"version": "2.0.0-preview.86"}
    assert row.message == (
        "This dbt is dbt Fusion 2.0.0-preview.86. The tool needs dbt-core. Open the tool "
        "from the virtual environment where your team runs dbt-core."
    )
    assert [c[1] for c in run.calls if c[0] != "git"] == ["--version"]


def test_dbt_core_passes_row_1(guide_project, guide_manifest, with_dbt, state_dir):
    out = "Core:\n  - installed: 1.12.8\n  - latest:    1.12.8 - Up to date!\n"
    run = _VersionSays(guide_project, guide_manifest, out)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert report.ready
    assert (report.results[0].key, dict(report.results[0].values)) == (
        "setup.ok.1",
        {"version": "1.12.8"},
    )


def test_no_project_file_fails_row_2(guide_project, guide_manifest, with_dbt):
    (guide_project / "dbt_project.yml").unlink()
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert [r.row for r in report.results] == [1, 2]
    assert report.results[1].message == copy.text("setup.fail.no_project")


def test_no_connection_fails_row_3(guide_project, guide_manifest, with_dbt, tmp_path):
    (guide_project / "profiles.yml").unlink()
    report = run_setup(
        guide_project,
        None,
        FakeRunner(guide_project, guide_manifest),
        {"HOME": str(tmp_path / "nohome")},
    )
    assert [r.row for r in report.results] == [1, 2, 3]
    assert report.results[2].message == copy.text("setup.fail.no_connection")


@pytest.mark.parametrize("broken", sorted(BROKEN_YAML))
@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_a_settings_file_the_tool_cannot_read_fails_row_3_and_names_the_file(
    guide_project, guide_manifest, with_dbt, name, broken
):
    path = guide_project / name
    path.write_bytes(BROKEN_YAML[broken])
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {})
    assert [r.row for r in report.results] == [1, 2, 3]
    assert report.results[2].message == copy.text("setup.fail.bad_file", path=str(path))
    assert [c[1:] for c in run.calls] == [("--version",)]


def test_debug_failure_fails_row_3_and_hides_row_4(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(guide_project, guide_manifest, debug=Completed(1, "", "x"))
    report = run_setup(guide_project, None, run, {})
    assert [r.row for r in report.results] == [1, 2, 3]
    assert report.results[2].message == copy.text("setup.fail.connect")


# The end of `dbt debug` against a Postgres that does not run (dbt 1.11).
DEBUG_REFUSED = (
    "\x1b[0m22:51:26  Registered adapter: postgres=1.11.0\n"
    "\x1b[0m22:51:26    Connection test: [\x1b[31mERROR\x1b[0m]\n\n"
    "\x1b[0m22:51:26  \x1b[31m1 check failed:\x1b[0m\n"
    "\x1b[0m22:51:26  dbt was unable to connect to the specified database.\n"
    "The database returned the following error:\n\n"
    "  >Database Error\n"
    '  connection to server at "localhost" (127.0.0.1), port 5432 failed: Connection refused\n'
    "  \tIs the server running on that host and accepting TCP/IP connections?\n  \n\n"
    "Check your database credentials and try again. For more information, visit:\n"
    "https://docs.getdbt.com/docs/configure-your-profile\n"
)


def test_debug_failure_shows_why_dbt_cannot_connect(guide_project, guide_manifest, with_dbt):
    """Issue #64 (persona test): the row said "ask your team for profiles.yml" and
    nothing else, for a wrong password and for a database that does not run."""
    run = FakeRunner(guide_project, guide_manifest, debug=Completed(1, DEBUG_REFUSED, ""))
    report = run_setup(guide_project, None, run, {})
    row = report.results[2]
    assert (row.row, row.ok) == (3, False)
    assert row.detail.splitlines()[0] == "dbt was unable to connect to the specified database."
    assert "port 5432 failed: Connection refused" in row.detail
    assert "\x1b" not in row.detail and "22:51:26" not in row.detail


def test_no_default_target_and_none_given_fails_row_3(guide_project, guide_manifest, with_dbt):
    path = guide_project / "profiles.yml"
    path.write_text(path.read_text().replace("  target: dev\n", ""))
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert report.results[-1].row == 3
    # The file is there, with targets: the text does not ask for the file.
    assert report.results[-1].message == copy.text("setup.fail.no_default_target")


@pytest.mark.parametrize(
    ("env", "chosen"),
    [({"DBT_TARGET": "prod"}, "prod"), ({}, "dev"), ({"DBT_TARGET": ""}, "dev")],
)
def test_a_default_target_in_one_env_var_call_is_read(
    guide_project, guide_manifest, with_dbt, env, chosen
):
    """Group 2 walk (issue #98): `target: "{{ env_var('DBT_TARGET', 'dev') }}"`
    got "Ask your team for the profiles.yml file"."""
    path = guide_project / "profiles.yml"
    path.write_text(
        path.read_text().replace(
            "  target: dev\n", "  target: \"{{ env_var('DBT_TARGET', 'dev') }}\"\n"
        )
    )
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), env)
    assert report.target is not None and report.target.name == chosen


def test_a_missing_adapter_is_not_called_a_connection_problem(
    guide_project, guide_manifest, with_dbt
):
    """Group 2 walk (issue #98): "Could not find adapter type snowflake" showed
    under "Check the password, the host and the network"."""
    out = "Encountered an error:\nRuntime Error\n  Could not find adapter type duckdb!\n"
    run = FakeRunner(guide_project, guide_manifest, debug=Completed(1, out, ""))
    report = run_setup(guide_project, None, run, {})
    row = report.results[2]
    assert (row.row, row.ok, row.key) == (3, False, "setup.fail.no_adapter")
    assert row.message == copy.text("setup.fail.no_adapter", adapter="duckdb")
    assert "Could not find adapter type duckdb" in row.detail


def test_default_schema_message_when_schema_missing(
    guide_project, guide_manifest, state_dir, with_dbt
):
    path = guide_project / "profiles.yml"
    path.write_text(path.read_text().replace("      schema: dbt_dana\n", ""))
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert report.results[2].message == copy.text("setup.ok.3.default_schema", target="dev")


def test_production_target_fails_row_4(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, "prod", run, {})
    assert [r.row for r in report.results] == [1, 2, 4]
    assert report.results[2].message == copy.text("setup.fail.production", name="prod")
    assert not any("--target" in c and "prod" in c for c in run.calls)


def test_parse_error_shows_the_error_and_its_reason(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(
        guide_project,
        guide_manifest,
        parse=Completed(2, "", "Running...\nCompilation Error in model fct_orders\n  bad"),
    )
    report = run_setup(guide_project, None, run, {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == copy.text("setup.fail.parse")
    assert last.detail == "Compilation Error in model fct_orders\nbad"


# `dbt parse` in a fresh clone of a project with packages.yml (dbt 1.12).
PARSE_NO_DEPS = (
    "\x1b[0m22:48:56  Running with dbt=1.12.8\n"
    "\x1b[0m22:48:56  Registered adapter: duckdb=1.11.1\n"
    "\x1b[0m22:48:57  [\x1b[31mERROR\x1b[0m]: Encountered an error:\n"
    "Compilation Error\n"
    "  dbt expects 1 package(s) based on packages specified in packages.yml, but found only "
    '0 package(s) installed in dbt_packages. Run "dbt deps" to install package dependencies.\n'
)


def test_parse_without_packages_says_to_run_dbt_deps(guide_project, guide_manifest, with_dbt):
    """Issue #64 (persona test): the row showed only "Compilation Error", the
    heading, and dropped the line that names the fix."""
    run = FakeRunner(guide_project, guide_manifest, parse=Completed(2, PARSE_NO_DEPS, ""))
    last = run_setup(guide_project, None, run, {}).results[-1]
    assert (last.row, last.ok) == (5, False)
    assert last.message == copy.text("setup.fail.parse.deps")
    assert "dbt deps" in last.message
    assert last.detail.splitlines()[0] == "Compilation Error"
    assert 'Run "dbt deps"' in last.detail


def test_unknown_manifest_schema_fails_row_5(guide_project, guide_manifest, with_dbt):
    data = json.loads(guide_manifest.read_text())
    data["metadata"]["dbt_schema_version"] = V99
    guide_manifest.write_text(json.dumps(data))
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == copy.text("map.fail.schema", version=V99)
    assert (last.key, dict(last.values)) == ("map.fail.schema", {"version": V99})


def test_parse_without_manifest_fails_row_5(guide_project, guide_manifest, with_dbt):
    class NoFile(FakeRunner):
        def __call__(self, args, cwd, timeout):
            if tuple(args)[1:2] == ("parse",):
                return Completed(0, "ok", "")
            return super().__call__(args, cwd, timeout)

    report = run_setup(guide_project, None, NoFile(guide_project, guide_manifest), {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == copy.text("setup.fail.parse.no_manifest", path="target/manifest.json")


def test_project_below_repo_root_passes_row_6(guide_project, guide_manifest, with_dbt):
    """Issue #72 (persona test): 7 of 8 public projects in a sub-folder of their
    repository failed row 6, and the advice ("open the tool in the repository
    root") ended at "This folder is not a dbt project"."""
    run = FakeRunner(guide_project, guide_manifest, repo=guide_project.parent)
    report = run_setup(guide_project, None, run, {})
    row = report.results[5]
    assert (row.row, row.ok) == (6, True)
    assert row.message == copy.text("setup.ok.6.sub", root=str(guide_project.parent))


def test_outside_a_repo_fails_row_6(guide_project, guide_manifest, with_dbt):
    class NoGit(FakeRunner):
        def __call__(self, args, cwd, timeout):
            if tuple(args)[:2] == ("git", "rev-parse"):
                return Completed(128, "", "fatal")
            return super().__call__(args, cwd, timeout)

    report = run_setup(guide_project, None, NoGit(guide_project, guide_manifest), {})
    assert report.results[-1].row == 6
    assert report.results[-1].message == copy.text("setup.fail.not_repo_root")


def test_no_state_fails_row_7(guide_project, guide_manifest, with_dbt):
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert [r.row for r in report.results][-1] == 7
    assert report.results[-1].message == copy.text("setup.fail.no_state")
    assert not report.ready


def test_state_dir_without_manifest_fails_row_7(guide_project, guide_manifest, with_dbt, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    _write_settings(guide_project, empty)
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert report.results[-1].message == copy.text("setup.fail.no_state")


def test_state_manifest_with_unknown_schema_uses_schema_message(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    data = json.loads(guide_manifest.read_text())
    data["metadata"]["dbt_schema_version"] = V99
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(data))
    _write_settings(guide_project, folder)
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    last = report.results[-1]
    assert last.row == 7 and not last.ok
    assert last.message == copy.text("map.fail.schema", version=V99)


def test_timeout_becomes_failed_row(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(guide_project, guide_manifest, timeout_on="parse")
    report = run_setup(guide_project, None, run, {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == "dbt did not finish in 10 minutes. The tool stopped it."
    assert (last.key, dict(last.values)) == ("run.fail.timeout", {"minutes": "10"})


def test_git_timeout_fails_row_6_with_the_git_text(
    guide_project, guide_manifest, state_dir, with_dbt
):
    run = FakeRunner(guide_project, guide_manifest, timeout_on="--show-toplevel")
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    last = report.results[-1]
    assert last.row == 6 and not last.ok
    assert last.message == "git did not finish in 10 minutes. The tool stopped it."
    assert (last.key, dict(last.values)) == ("run.fail.timeout.git", {"minutes": "10"})


def test_save_state_dir_git_timeout_raises_the_git_text(guide_project, guide_manifest, tmp_path):
    from dbtw.core.gitops import GitError

    run = FakeRunner(guide_project, guide_manifest, timeout_on="--git-path")
    with pytest.raises(GitError) as caught:
        save_state_dir(guide_project, _state_folder(tmp_path / "s"), run)
    assert (caught.value.key, dict(caught.value.values)) == (
        "run.fail.timeout.git",
        {"minutes": "10"},
    )
    assert not settings_path(guide_project).exists()


@pytest.mark.parametrize("content", ["not json", "{}", '{"metadata": {}}'])
def test_damaged_state_manifest_fails_row_7_with_its_own_text(
    guide_project, guide_manifest, with_dbt, tmp_path, content
):
    folder = tmp_path / "damaged"
    folder.mkdir()
    (folder / "manifest.json").write_text(content)
    _write_settings(guide_project, folder)
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    last = report.results[-1]
    assert last.row == 7 and not last.ok
    assert last.message == copy.text("setup.fail.state_unreadable", folder=str(folder))


def test_missing_state_folder_fails_row_7_with_no_state(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    _write_settings(guide_project, tmp_path / "gone")
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert report.results[-1].message == copy.text("setup.fail.no_state")


def _state_folder(folder: Path) -> Path:
    """A folder with a production project map in it."""
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text("{}")
    return folder


def test_save_state_dir_writes_settings_and_exclude_in_a_repo(guide_project, tmp_path):
    _git(guide_project, "init", "-q")
    save_state_dir(guide_project, _state_folder(tmp_path / "s"), run_command)
    assert json.loads(settings_path(guide_project).read_text()) == {
        "state_dir": str((tmp_path / "s").resolve())
    }
    exclude = (guide_project / ".git" / "info" / "exclude").read_text().splitlines()
    assert ".dbtw/" in exclude


def test_save_state_dir_adds_exclude_line_once(guide_project, tmp_path):
    _git(guide_project, "init", "-q")
    save_state_dir(guide_project, _state_folder(tmp_path / "a"), run_command)
    save_state_dir(guide_project, _state_folder(tmp_path / "b"), run_command)
    exclude = (guide_project / ".git" / "info" / "exclude").read_text().splitlines()
    assert exclude.count(".dbtw/") == 1
    assert json.loads(settings_path(guide_project).read_text())["state_dir"] == str(
        (tmp_path / "b").resolve()
    )


def test_save_state_dir_in_a_worktree_uses_the_exclude_path_git_reports(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    (main / "f.txt").write_text("x")
    _git(main, "add", "f.txt")
    _git(main, "commit", "-q", "-m", "first")
    tree = tmp_path / "tree"
    _git(main, "worktree", "add", "-q", str(tree), "-b", "side")
    assert (tree / ".git").is_file()
    # save_state_dir reads target-path, so the worktree needs a dbt project file.
    (tree / "dbt_project.yml").write_text("name: p\n")
    save_state_dir(tree, _state_folder(tmp_path / "s"), run_command)
    reported = subprocess.run(
        ["git", "rev-parse", "--git-path", "info/exclude"],
        cwd=tree,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    exclude = tree / reported
    assert ".dbtw/" in exclude.read_text().splitlines()
    assert (tree / ".git").is_file()


def test_save_state_dir_outside_a_repo_raises_and_writes_nothing(tmp_path):
    project = tmp_path / "plain"
    project.mkdir()
    with pytest.raises(NotAGitRepositoryError) as caught:
        save_state_dir(project, tmp_path / "s", run_command)
    assert str(caught.value) == copy.text("setup.fail.not_repo_root")
    assert not (project / ".git").exists()
    assert not settings_path(project).exists()


def test_error_detail():
    assert error_detail("a\n  Compilation Error in x \nb") == "Compilation Error in x\nb"
    assert error_detail("a\nlast line\n\n") == "last line"
    assert error_detail("error lower\nlast") == "last"
    assert error_detail("") == ""
    long = "Database Error\n" + "\n".join(f"line {i}" for i in range(20))
    assert len(error_detail(long).splitlines()) == 8


def test_an_unreadable_project_map_fails_row_5(guide_project, tmp_path, state_dir, with_dbt):
    broken = tmp_path / "broken_manifest.json"
    broken.write_text("{not json", encoding="utf-8")
    run = FakeRunner(guide_project, broken)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert not report.ready
    assert report.results[-1].row == 5
    assert report.results[-1].message == copy.text(
        "setup.fail.parse.unreadable", path="target/manifest.json"
    )


def test_parse_project_returns_the_map_on_success(guide_project, guide_manifest, with_dbt):
    from dbtw.core.profiles import Target
    from dbtw.core.projectmap import ProjectMap
    from dbtw.core.setup import parse_project

    run = FakeRunner(guide_project, guide_manifest)
    target = Target("dev", "dbt_dana", "duckdb", True)
    found = parse_project(guide_project, with_dbt, target, run)
    assert isinstance(found, ProjectMap)
    assert found.project_name == "guide_shop"
    assert run.calls == [(str(with_dbt), "parse", "--target", "dev")]


def test_parse_project_reads_the_map_from_the_target_path(guide_project, guide_manifest, with_dbt):
    """Issue #96. With target-path set, dbt writes the map there, not in target/.
    A stale target/manifest.json is not read."""
    from dbtw.core.profiles import Target
    from dbtw.core.projectmap import ProjectMap
    from dbtw.core.setup import parse_project

    config = guide_project / "dbt_project.yml"
    config.write_text(config.read_text() + 'target-path: "build_out"\n', encoding="utf-8")

    class ToBuildOut(FakeRunner):
        def __call__(self, args, cwd, timeout):
            done = super().__call__(args, cwd, timeout)
            if tuple(args)[1:2] == ("parse",):
                (guide_project / "build_out").mkdir(exist_ok=True)
                (guide_project / "target" / "manifest.json").replace(
                    guide_project / "build_out" / "manifest.json"
                )
                (guide_project / "target" / "manifest.json").write_text("{stale", encoding="utf-8")
            return done

    target = Target("dev", "dbt_dana", "duckdb", True)
    found = parse_project(
        guide_project, with_dbt, target, ToBuildOut(guide_project, guide_manifest)
    )
    assert isinstance(found, ProjectMap)


def test_parse_without_a_map_in_the_target_path_names_that_path(
    guide_project, guide_manifest, with_dbt
):
    from dbtw.core.profiles import Target
    from dbtw.core.setup import CheckResult, parse_project

    config = guide_project / "dbt_project.yml"
    config.write_text(config.read_text() + 'target-path: "build_out"\n', encoding="utf-8")
    target = Target("dev", "dbt_dana", "duckdb", True)
    found = parse_project(
        guide_project, with_dbt, target, FakeRunner(guide_project, guide_manifest)
    )
    assert isinstance(found, CheckResult)
    assert found.key == "setup.fail.parse.no_manifest"
    assert found.values == {"path": "build_out/manifest.json"}


class _Raising(FakeRunner):
    """Raises `error` for each command whose first word is `program` (git) or a dbt `step`."""

    def __init__(self, project: Path, manifest: Path, error: OSError, when: str) -> None:
        super().__init__(project, manifest)
        self.error = error
        self.when = when

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        cmd = tuple(args)
        if cmd[0] == self.when or cmd[1:2] == (self.when,):
            self.calls.append(cmd)
            raise self.error
        return super().__call__(args, cwd, timeout)


@pytest.mark.parametrize(
    "error", [FileNotFoundError(2, "No such file"), PermissionError(13, "Permission denied")]
)
def test_dbt_that_cannot_run_fails_row_1(guide_project, guide_manifest, with_dbt, error):
    run = _Raising(guide_project, guide_manifest, error, "--version")
    report = run_setup(guide_project, None, run, {})
    assert [(r.row, r.ok, r.key) for r in report.results] == [(1, False, "setup.fail.dbt_missing")]
    assert report.results[0].message == copy.text("setup.fail.dbt_missing")


def test_dbt_that_cannot_run_at_parse_fails_row_5(guide_project, guide_manifest, with_dbt):
    run = _Raising(guide_project, guide_manifest, PermissionError(13, "denied"), "parse")
    report = run_setup(guide_project, None, run, {})
    last = report.results[-1]
    assert (last.row, last.ok, last.key) == (5, False, "setup.fail.dbt_missing")


def test_missing_git_fails_row_6(guide_project, guide_manifest, with_dbt):
    run = _Raising(guide_project, guide_manifest, FileNotFoundError(2, "git"), "git")
    report = run_setup(guide_project, None, run, {})
    assert [r.row for r in report.results] == [1, 2, 3, 4, 5, 6]
    last = report.results[-1]
    assert (last.ok, last.key) == (False, "setup.fail.git_missing")
    assert last.message == "The tool cannot find git. Install git, then check again."


def test_save_state_dir_with_missing_git_raises_and_writes_nothing(guide_project, guide_manifest):
    from dbtw.core.gitops import GitError

    run = _Raising(guide_project, guide_manifest, FileNotFoundError(2, "git"), "git")
    with pytest.raises(GitError) as caught:
        save_state_dir(guide_project, guide_project, run)
    assert caught.value.key == "setup.fail.git_missing"
    assert not settings_path(guide_project).exists()


def test_save_state_dir_expands_the_home_folder(guide_project, tmp_path, monkeypatch):
    home = tmp_path / "home"
    _state_folder(home / "ci-state")
    monkeypatch.setenv("HOME", str(home))
    _git(guide_project, "init", "-q")
    save_state_dir(guide_project, Path("~/ci-state"), run_command)
    saved = json.loads(settings_path(guide_project).read_text())["state_dir"]
    assert saved == str((home / "ci-state").resolve())


def test_save_state_dir_reads_a_relative_folder_from_the_project(
    guide_project, tmp_path, monkeypatch
):
    elsewhere = tmp_path / "server-cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    _state_folder(guide_project / "ci-state")
    _git(guide_project, "init", "-q")
    save_state_dir(guide_project, Path("ci-state"), run_command)
    saved = json.loads(settings_path(guide_project).read_text())["state_dir"]
    assert saved == str((guide_project / "ci-state").resolve())


def test_save_state_dir_refuses_a_folder_without_a_project_map(guide_project, tmp_path):
    from dbtw.core.setup import StateFolderError

    _git(guide_project, "init", "-q")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(StateFolderError) as caught:
        save_state_dir(guide_project, empty, run_command)
    assert caught.value.key == "setup.fail.state_folder"
    assert str(caught.value) == (
        f"The folder {empty.resolve()} has no manifest.json file. "
        "Give the folder that holds the production project map."
    )
    assert not settings_path(guide_project).exists()
    exclude = guide_project / ".git" / "info" / "exclude"
    assert ".dbtw/" not in exclude.read_text().splitlines()


def test_save_state_dir_writes_no_settings_when_the_exclude_write_fails(guide_project, tmp_path):
    _git(guide_project, "init", "-q")
    exclude = guide_project / ".git" / "info" / "exclude"
    exclude.unlink()
    exclude.mkdir()  # A folder in place of the file: git can say the path, but no one can write it.
    with pytest.raises(StateWriteError) as caught:
        save_state_dir(guide_project, _state_folder(tmp_path / "s"), run_command)
    assert caught.value.key == "setup.fail.state_write"
    assert dict(caught.value.values) == {"path": str(exclude)}
    assert not settings_path(guide_project).exists()


def test_save_state_dir_says_which_file_when_the_exclude_file_is_read_only(guide_project, tmp_path):
    _git(guide_project, "init", "-q")
    exclude = guide_project / ".git" / "info" / "exclude"
    exclude.write_text("# nothing yet\n")
    exclude.chmod(0o444)
    try:
        with pytest.raises(StateWriteError) as caught:
            save_state_dir(guide_project, _state_folder(tmp_path / "s"), run_command)
    finally:
        exclude.chmod(0o644)
    assert str(caught.value) == (
        f"The tool cannot write {exclude}. Check that you can write to the project folder, "
        "then try again."
    )
    assert not settings_path(guide_project).exists()


def test_save_state_dir_says_which_file_when_the_settings_write_fails(guide_project, tmp_path):
    _git(guide_project, "init", "-q")
    (guide_project / ".dbtw").write_text("")  # A file in place of the folder.
    with pytest.raises(StateWriteError) as caught:
        save_state_dir(guide_project, _state_folder(tmp_path / "s"), run_command)
    assert caught.value.key == "setup.fail.state_write"
    assert dict(caught.value.values) == {"path": str(settings_path(guide_project))}


@pytest.mark.parametrize(
    ("line", "setting"),
    [
        ('model-paths: "models"', "model-paths"),
        ("seed-paths: [1, 2]", "seed-paths"),
        ("snapshot-paths: {a: b}", "snapshot-paths"),
        ("macro-paths: 5", "macro-paths"),
    ],
)
def test_a_bad_path_setting_fails_row_5_with_its_own_text(
    guide_project, guide_manifest, state_dir, with_dbt, line, setting
):
    project = guide_project / "dbt_project.yml"
    project.write_text(project.read_text() + line + "\n")
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert not report.ready
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == copy.text("setup.fail.bad_paths", setting=setting)
    assert last.message != copy.text("setup.fail.parse.unreadable", path="target/manifest.json")


def test_a_bad_path_setting_fails_row_7_with_its_own_text(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    folder = tmp_path / "state"
    folder.mkdir()
    (folder / "manifest.json").write_text(guide_manifest.read_text())
    _write_settings(guide_project, folder)
    project = guide_project / "dbt_project.yml"
    project.write_text(project.read_text() + 'seed-paths: "seeds"\n')
    from dbtw.core.setup import CheckResult, load_production

    last = load_production(guide_project)
    assert isinstance(last, CheckResult)
    assert last.row == 7 and not last.ok
    assert last.message == copy.text("setup.fail.bad_paths", setting="seed-paths")


@pytest.mark.parametrize(
    ("target_path", "given"),
    [
        (None, "target"),
        (None, "target/prod"),
        ("build_out", "build_out"),
        ("build_out", "target"),
    ],
)
def test_save_state_dir_refuses_the_folder_where_dbt_writes(
    guide_project, target_path: str | None, given: str
):
    from dbtw.core.setup import StateIsTargetError

    _git(guide_project, "init", "-q")
    if target_path is not None:
        config = guide_project / "dbt_project.yml"
        config.write_text(config.read_text() + f'target-path: "{target_path}"\n', encoding="utf-8")
    folder = _state_folder(guide_project / given)
    with pytest.raises(StateIsTargetError) as caught:
        save_state_dir(guide_project, Path(given), run_command)
    assert caught.value.key == "setup.fail.state_is_target"
    assert str(caught.value) == (
        f"The folder {folder.resolve()} is where dbt writes its own output. "
        "Give a separate folder for the production project map."
    )
    assert not settings_path(guide_project).exists()


def test_save_state_dir_accepts_a_folder_beside_the_target_folder(guide_project):
    _git(guide_project, "init", "-q")
    _state_folder(guide_project / "target-prod")
    save_state_dir(guide_project, Path("target-prod"), run_command)
    saved = json.loads(settings_path(guide_project).read_text())["state_dir"]
    assert saved == str((guide_project / "target-prod").resolve())


@pytest.mark.parametrize("content", ["name: p\ntarget-path: 5\n", "name: [p\n", None])
def test_save_state_dir_refuses_when_target_path_cannot_be_read(
    guide_project, tmp_path, content: str | None
):
    from dbtw.core.setup import TargetPathError

    _git(guide_project, "init", "-q")
    config = guide_project / "dbt_project.yml"
    if content is None:
        config.unlink()
    else:
        config.write_text(content, encoding="utf-8")
    with pytest.raises(TargetPathError) as caught:
        save_state_dir(guide_project, _state_folder(tmp_path / "s"), run_command)
    assert str(caught.value) == (
        "The tool cannot read the setting target-path in dbt_project.yml. "
        "Check the file with your team."
    )
    assert not settings_path(guide_project).exists()


# ------------------------------------------------- a target that writes where production writes


def _add_target(project: Path, name: str, schema: str, path: str = "guide_shop.duckdb") -> None:
    """Add a duckdb target `name` to the profile of the fixture project."""
    profiles = project / "profiles.yml"
    profiles.write_text(
        profiles.read_text() + f"    {name}:\n      type: duckdb\n      path: {path}\n"
        f"      schema: {schema}\n"
    )


def _edit_nodes(manifest: Path, dest: Path, **changes: Mapping[str, object]) -> Path:
    """Write `manifest` to `dest` with the fields of some nodes changed, by node name."""
    data = json.loads(manifest.read_text())
    for node in data["nodes"].values():
        node.update(changes.get(node["name"], {}))
    dest.write_text(json.dumps(data))
    return dest


def test_a_target_with_another_name_that_writes_to_production_fails_row_4(
    guide_project, guide_manifest, state_dir, with_dbt, tmp_path
):
    # `live` is not a production name, but its parse puts each model in the
    # production schema: the parse writes the production map.
    _add_target(guide_project, "live", "analytics")
    run = FakeRunner(guide_project, state_dir / "manifest.json")
    report = run_setup(guide_project, "live", run, {})
    assert not report.ready
    assert [r.row for r in report.results] == [1, 2, 3, 4]
    failed = report.results[-1]
    assert (failed.ok, failed.key) == (False, "setup.fail.writes_to_production")
    assert dict(failed.values) == {
        "name": "live",
        "relation": "guide_shop.analytics.country_codes",
    }
    assert report.target is not None and report.target.name == "live"


def test_the_production_check_compares_names_without_case(
    guide_project, guide_manifest, state_dir, with_dbt, tmp_path
):
    # Snowflake writes an unquoted name in capitals: the two maps name one table.
    loud = {"database": "GUIDE_SHOP", "schema": "ANALYTICS", "alias": "FCT_ORDERS"}
    _edit_nodes(state_dir / "manifest.json", state_dir / "manifest.json", fct_orders=loud)
    dev = _edit_nodes(guide_manifest, tmp_path / "dev.json", fct_orders={"schema": "analytics"})
    report = run_setup(guide_project, None, FakeRunner(guide_project, dev), {})
    assert report.results[-1].key == "setup.fail.writes_to_production"
    assert report.results[-1].values["relation"] == "guide_shop.analytics.fct_orders"


def test_one_model_with_a_schema_that_ignores_the_target_fails_row_4(
    guide_project, guide_manifest, state_dir, with_dbt, tmp_path
):
    # A team macro that writes the custom schema `marts` for every target: dev
    # and prod both write fct_orders to guide_shop.marts.fct_orders.
    _edit_nodes(
        state_dir / "manifest.json", state_dir / "manifest.json", fct_orders={"schema": "marts"}
    )
    dev = _edit_nodes(guide_manifest, tmp_path / "dev.json", fct_orders={"schema": "marts"})
    report = run_setup(guide_project, None, FakeRunner(guide_project, dev), {})
    assert [r.row for r in report.results] == [1, 2, 3, 4]
    assert dict(report.results[-1].values) == {
        "name": "dev",
        "relation": "guide_shop.marts.fct_orders",
    }


def test_custom_schemas_with_the_target_prefix_pass(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    # dbt's own generate_schema_name: <target schema>_<custom schema>.
    dev = _edit_nodes(
        guide_manifest, tmp_path / "dev.json", fct_orders={"schema": "dbt_dana_marts"}
    )
    folder = tmp_path / "ci-state"
    production_manifest(dev, folder / "manifest.json")
    assert "analytics_marts" in (folder / "manifest.json").read_text()
    _write_settings(guide_project, folder)
    report = run_setup(guide_project, None, FakeRunner(guide_project, dev), {})
    assert report.ready, [(r.row, r.key) for r in report.results]


def test_a_dev_target_in_another_database_with_the_production_schema_passes(
    guide_project, guide_manifest, state_dir, with_dbt, tmp_path
):
    _add_target(guide_project, "sandbox", "analytics", path="sandbox.duckdb")
    names = ("stg_shop__customers", "stg_shop__orders", "dim_customers", "fct_orders")
    dev = _edit_nodes(
        state_dir / "manifest.json",
        tmp_path / "dev.json",
        country_codes={"database": "sandbox"},
        **{name: {"database": "sandbox"} for name in names},
    )
    report = run_setup(guide_project, "sandbox", FakeRunner(guide_project, dev), {})
    assert report.ready, [(r.row, r.key) for r in report.results]


def test_an_ephemeral_model_in_the_production_schema_passes(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    # An ephemeral model makes no table, so dbt writes nothing at its relation.
    ephemeral = {"schema": "analytics", "config": {"materialized": "ephemeral"}}
    dev = _edit_nodes(guide_manifest, tmp_path / "dev.json", stg_shop__orders=ephemeral)
    folder = tmp_path / "ci-state"
    production_manifest(dev, folder / "manifest.json")
    _edit_nodes(folder / "manifest.json", folder / "manifest.json", stg_shop__orders=ephemeral)
    _write_settings(guide_project, folder)
    report = run_setup(guide_project, None, FakeRunner(guide_project, dev), {})
    assert report.ready, [(r.row, r.key) for r in report.results]


def test_the_production_check_needs_the_parse_and_the_state(
    guide_project, guide_manifest, with_dbt
):
    # No state folder: row 4 passes on the name, and row 7 stops the setup.
    _add_target(guide_project, "live", "analytics")
    report = run_setup(guide_project, "live", FakeRunner(guide_project, guide_manifest), {})
    assert [r.row for r in report.results] == [1, 2, 3, 4, 5, 6, 7]
    assert report.results[-1].key == "setup.fail.no_state"
    assert not report.ready


def test_a_snapshot_in_one_schema_for_every_target_passes(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    # A snapshot with `target_schema` writes to one schema for each target.
    data = json.loads(guide_manifest.read_text())
    snapshot = dict(data["nodes"]["model.guide_shop.fct_orders"])
    snapshot.update(
        resource_type="snapshot",
        name="orders_snapshot",
        alias="orders_snapshot",
        unique_id="snapshot.guide_shop.orders_snapshot",
        schema="snapshots",
        config={**snapshot["config"], "materialized": "snapshot"},
    )
    data["nodes"][snapshot["unique_id"]] = snapshot
    dev = tmp_path / "dev.json"
    dev.write_text(json.dumps(data))
    folder = tmp_path / "ci-state"
    production_manifest(dev, folder / "manifest.json")
    assert '"schema": "analytics_snapshots"' in (folder / "manifest.json").read_text()
    _edit_nodes(
        folder / "manifest.json", folder / "manifest.json", orders_snapshot={"schema": "snapshots"}
    )
    _write_settings(guide_project, folder)
    report = run_setup(guide_project, None, FakeRunner(guide_project, dev), {})
    assert report.ready, [(r.row, r.key) for r in report.results]


def test_one_model_is_counted_in_the_singular(
    guide_project, guide_manifest, state_dir, with_dbt, tmp_path
):
    """Persona round 4, U11: "dbt read 1 models." The count picks the text for one."""
    raw = json.loads(guide_manifest.read_text(encoding="utf-8"))
    models = [uid for uid, node in raw["nodes"].items() if node["resource_type"] == "model"]
    for uid in models[1:]:
        del raw["nodes"][uid]
    one = tmp_path / "one_model_manifest.json"
    one.write_text(json.dumps(raw), encoding="utf-8")
    run = FakeRunner(guide_project, one)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert report.results[4].key == "setup.ok.5.one"
    assert report.results[4].message == "dbt read 1 model."


def test_row_4_names_the_schema_macro_of_the_project(
    guide_project, guide_manifest, state_dir, with_dbt, tmp_path
):
    """ngods (issue #78): the macro of the project sends each target to one
    schema, so "Select your own development target" cannot fix it."""
    macros = guide_project / "macros"
    macros.mkdir(exist_ok=True)
    (macros / "schema.sql").write_text(
        "{% macro generate_schema_name(custom_schema_name, node) -%}\n"
        "  {{ custom_schema_name }}\n{%- endmacro %}\n",
        encoding="utf-8",
    )
    _edit_nodes(
        state_dir / "manifest.json", state_dir / "manifest.json", fct_orders={"schema": "marts"}
    )
    dev = _edit_nodes(guide_manifest, tmp_path / "dev.json", fct_orders={"schema": "marts"})
    report = run_setup(guide_project, None, FakeRunner(guide_project, dev), {})
    failed = report.results[-1]
    assert (failed.row, failed.key) == (4, "setup.fail.writes_to_production.macro")
    assert "generate_schema_name" in copy.text(failed.key, **dict(failed.values))
