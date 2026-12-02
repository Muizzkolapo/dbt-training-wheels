from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from dbtw.core import copy
from dbtw.core.dbtrun import (
    CommandTimeoutError,
    Completed,
    find_dbt,
    run_command,
)


def test_find_dbt_prefers_project_venv(tmp_path: Path) -> None:
    dbt = tmp_path / ".venv" / "bin" / "dbt"
    dbt.parent.mkdir(parents=True)
    dbt.write_text("#!/bin/sh\n")
    assert find_dbt(tmp_path) == dbt


def test_find_dbt_none_when_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert find_dbt(tmp_path) is None


def test_find_dbt_falls_back_to_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/dbt")
    assert find_dbt(tmp_path) == Path("/usr/bin/dbt")


def test_run_command_timeout_text(tmp_path: Path) -> None:
    with pytest.raises(CommandTimeoutError) as caught:
        run_command([sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, 0.2)
    assert str(caught.value) == copy.text("run.fail.timeout", minutes="0")


def test_run_command_returns_nonzero_exit_without_raising(tmp_path: Path) -> None:
    done = run_command(
        [sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err'); sys.exit(3)"],
        tmp_path,
        30.0,
    )
    assert done == Completed(returncode=3, stdout="out\n", stderr="err")


def test_run_command_missing_program_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_command(["dbtw-no-such-program"], tmp_path, 5.0)
