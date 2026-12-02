from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest

from dbtw.core import copy
from dbtw.core.dbtrun import DEFAULT_TIMEOUT, CommandTimeoutError, Completed
from dbtw.core.setup import (
    first_error_line,
    run_setup,
    save_state_dir,
    settings_path,
)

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
            raise CommandTimeoutError("dbt did not finish in 10 minutes. The tool stopped it.")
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


@pytest.fixture
def state_dir(tmp_path: Path, guide_project: Path, guide_manifest: Path) -> Path:
    folder = tmp_path / "ci-state"
    folder.mkdir()
    shutil.copyfile(guide_manifest, folder / "manifest.json")
    save_state_dir(guide_project, folder)
    return folder


@pytest.fixture
def with_dbt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    fake = tmp_path / "bin" / "dbt"
    fake.parent.mkdir()
    fake.write_text("")
    monkeypatch.setattr("dbtw.core.setup.find_dbt", lambda project: fake)
    return fake


def _git_dir(project: Path) -> None:
    (project / ".git").mkdir(exist_ok=True)


def test_all_rows_pass_with_fixture(guide_project, guide_manifest, state_dir, with_dbt):
    _git_dir(guide_project)
    run = FakeRunner(guide_project, guide_manifest)
    report = run_setup(guide_project, None, run, {"HOME": str(guide_project)})
    assert report.ready
    assert [r.row for r in report.results] == [1, 2, 3, 4, 5, 6, 7]
    assert report.target is not None and report.target.name == "dev"
    assert report.results[0].message == copy.text("setup.ok.1", version="1.8.2")
    assert report.results[2].message == copy.text("setup.ok.3", target="dev", schema="dbt_dana")
    assert report.results[4].message == copy.text(
        "setup.ok.5", count=report.results[4].message.split()[2]
    )
    assert report.results[6].message == copy.text("setup.ok.7", folder=str(state_dir))
    assert set(run.timeouts) == {DEFAULT_TIMEOUT}
    assert ("x", "debug", "--target", "dev") not in run.calls
    assert any(c[1:] == ("debug", "--target", "dev") for c in run.calls)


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


def test_debug_failure_fails_row_3_and_hides_row_4(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(guide_project, guide_manifest, debug=Completed(1, "", "x"))
    report = run_setup(guide_project, None, run, {})
    assert [r.row for r in report.results] == [1, 2, 3]
    assert report.results[2].message == copy.text("setup.fail.no_connection")


def test_no_default_target_and_none_given_fails_row_3(guide_project, guide_manifest, with_dbt):
    path = guide_project / "profiles.yml"
    path.write_text(path.read_text().replace("  target: dev\n", ""))
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert report.results[-1].row == 3
    assert report.results[-1].message == copy.text("setup.fail.no_connection")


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


def test_parse_error_shows_first_error_line(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(
        guide_project,
        guide_manifest,
        parse=Completed(2, "", "Running...\nCompilation Error in model fct_orders\n  bad"),
    )
    report = run_setup(guide_project, None, run, {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == copy.text("setup.fail.parse")
    assert last.detail == "Compilation Error in model fct_orders"


def test_unknown_manifest_schema_fails_row_5(guide_project, guide_manifest, with_dbt):
    data = json.loads(guide_manifest.read_text())
    data["metadata"]["dbt_schema_version"] = "https://schemas.getdbt.com/dbt/manifest/v99.json"
    guide_manifest.write_text(json.dumps(data))
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert "v99" in last.message or "99" in last.message


def test_project_below_repo_root_fails_row_6(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(guide_project, guide_manifest, repo=guide_project.parent)
    report = run_setup(guide_project, None, run, {})
    assert [r.row for r in report.results] == [1, 2, 3, 4, 5, 6]
    assert report.results[-1].message == copy.text("setup.fail.not_repo_root")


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
    _git_dir(guide_project)
    empty = tmp_path / "empty"
    empty.mkdir()
    save_state_dir(guide_project, empty)
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    assert report.results[-1].message == copy.text("setup.fail.no_state")


def test_state_manifest_with_unknown_schema_uses_schema_message(
    guide_project, guide_manifest, with_dbt, tmp_path
):
    data = json.loads(guide_manifest.read_text())
    data["metadata"]["dbt_schema_version"] = "https://schemas.getdbt.com/dbt/manifest/v99.json"
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(data))
    save_state_dir(guide_project, folder)
    report = run_setup(guide_project, None, FakeRunner(guide_project, guide_manifest), {})
    last = report.results[-1]
    assert last.row == 7 and not last.ok
    assert last.message != copy.text("setup.fail.no_state")


def test_timeout_becomes_failed_row(guide_project, guide_manifest, with_dbt):
    run = FakeRunner(guide_project, guide_manifest, timeout_on="parse")
    report = run_setup(guide_project, None, run, {})
    last = report.results[-1]
    assert last.row == 5 and not last.ok
    assert last.message == "dbt did not finish in 10 minutes. The tool stopped it."


def test_save_state_dir_writes_settings(guide_project, tmp_path):
    _git_dir(guide_project)
    save_state_dir(guide_project, tmp_path / "s")
    assert json.loads(settings_path(guide_project).read_text()) == {
        "state_dir": str(tmp_path / "s")
    }


def test_save_state_dir_adds_exclude_line_once(guide_project, tmp_path):
    _git_dir(guide_project)
    save_state_dir(guide_project, tmp_path / "a")
    save_state_dir(guide_project, tmp_path / "b")
    exclude = (guide_project / ".git" / "info" / "exclude").read_text().splitlines()
    assert exclude.count(".dbtw/") == 1


def test_first_error_line():
    assert first_error_line("a\n  Compilation Error in x \nb") == "Compilation Error in x"
    assert first_error_line("a\nlast line\n\n") == "last line"
    assert first_error_line("error lower\nlast") == "last"
    assert first_error_line("") == ""
