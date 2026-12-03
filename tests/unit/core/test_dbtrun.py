from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from dbtw.core import copy
from dbtw.core.dbtrun import (
    DEFER_COMMANDS,
    CommandTimeoutError,
    Completed,
    DbtContext,
    dbt_command,
    find_dbt,
    run_command,
    run_dbt,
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


def _ctx(tmp_path: Path, target: str = "dev_jane", state: bool = True) -> DbtContext:
    state_dir = tmp_path / "state"
    if state:
        state_dir.mkdir()
        (state_dir / "manifest.json").write_text("{}")
    return DbtContext(
        dbt=Path("/x/dbt"), project=tmp_path, target=target, state_dir=state_dir if state else None
    )


def test_dbt_command_adds_target(tmp_path: Path) -> None:
    cmd = dbt_command(_ctx(tmp_path), "parse", "--quiet")
    assert cmd == ["/x/dbt", "parse", "--quiet", "--target", "dev_jane"]


@pytest.mark.parametrize("sub", sorted(DEFER_COMMANDS))
def test_defer_commands_add_state(tmp_path: Path, sub: str) -> None:
    cmd = dbt_command(_ctx(tmp_path), sub, "--select", "a")
    assert cmd == [
        "/x/dbt", sub, "--select", "a", "--target", "dev_jane",
        "--defer", "--state", str(tmp_path / "state"),
    ]  # fmt: skip
    assert "--favor-state" not in cmd


def test_defer_commands_are_build_test_seed_show() -> None:
    assert DEFER_COMMANDS == {"build", "test", "seed", "show"}


@pytest.mark.parametrize("sub", ["parse", "debug"])
def test_parse_and_debug_do_not_defer(tmp_path: Path, sub: str) -> None:
    cmd = dbt_command(_ctx(tmp_path, state=False), sub)
    assert cmd == ["/x/dbt", sub, "--target", "dev_jane"]


@pytest.mark.parametrize("name", ["prod", "PROD", "Production", "prd"])
@pytest.mark.parametrize("sub", ["parse", "debug", "build", "test", "seed", "show"])
def test_production_target_refused_for_every_subcommand(
    tmp_path: Path, sub: str, name: str
) -> None:
    with pytest.raises(copy.CopyError) as caught:
        dbt_command(_ctx(tmp_path, target=name), sub)
    assert str(caught.value) == copy.text("setup.fail.production", name=name)


def test_missing_state_dir_is_refused(tmp_path: Path) -> None:
    with pytest.raises(copy.CopyError) as caught:
        dbt_command(_ctx(tmp_path, state=False), "build")
    assert str(caught.value) == copy.text("setup.fail.no_state")


def test_state_folder_without_manifest_is_refused(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    ctx = DbtContext(Path("/x/dbt"), tmp_path, "dev", tmp_path / "state")
    with pytest.raises(copy.CopyError) as caught:
        dbt_command(ctx, "test")
    assert str(caught.value) == copy.text("setup.fail.no_state")


def test_state_folder_gone_is_refused_with_folder_name(tmp_path: Path) -> None:
    ctx = DbtContext(Path("/x/dbt"), tmp_path, "dev", tmp_path / "gone")
    with pytest.raises(copy.CopyError) as caught:
        dbt_command(ctx, "seed")
    assert str(caught.value) == copy.text("run.fail.state_gone", folder=str(tmp_path / "gone"))


def test_run_dbt_passes_built_command_project_and_timeout(tmp_path: Path) -> None:
    seen: list[tuple[list[str], Path, float]] = []

    def fake(args, cwd, timeout):  # type: ignore[no-untyped-def]
        seen.append((list(args), cwd, timeout))
        return Completed(0, "ok", "")

    done = run_dbt(_ctx(tmp_path), "parse", run=fake, timeout=5.0)
    assert done == Completed(0, "ok", "")
    assert seen == [(["/x/dbt", "parse", "--target", "dev_jane"], tmp_path, 5.0)]


def test_run_dbt_refuses_production_before_running(tmp_path: Path) -> None:
    calls: list[object] = []

    def fake(args, cwd, timeout):  # type: ignore[no-untyped-def]
        calls.append(args)
        return Completed(0, "", "")

    with pytest.raises(copy.CopyError):
        run_dbt(_ctx(tmp_path, target="prod"), "parse", run=fake)
    assert calls == []


def test_state_path_that_is_a_file_is_refused_as_no_state(tmp_path: Path) -> None:
    afile = tmp_path / "state"
    afile.write_text("not a folder")
    ctx = DbtContext(Path("/x/dbt"), tmp_path, "dev", afile)
    with pytest.raises(copy.CopyError) as caught:
        dbt_command(ctx, "build")
    assert str(caught.value) == copy.text("setup.fail.no_state")


def test_target_flag_is_built_only_in_dbtrun() -> None:
    src = Path(__file__).resolve().parents[3] / "src" / "dbtw"
    files = list(src.rglob("*.py"))
    assert len(files) > 1
    assert "--target" in (src / "core" / "dbtrun.py").read_text()
    offenders = [
        str(p.relative_to(src))
        for p in files
        if p.name != "dbtrun.py" and "--target" in p.read_text()
    ]
    assert offenders == []


@pytest.fixture
def locked_state(tmp_path: Path) -> Iterator[Path]:
    """A state folder with a manifest.json inside a folder that nobody can read."""
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    locked = tmp_path / "locked"
    state = locked / "state"
    state.mkdir(parents=True)
    (state / "manifest.json").write_text("{}")
    locked.chmod(0)
    try:
        yield state
    finally:
        locked.chmod(0o755)


@pytest.mark.parametrize("sub", sorted(DEFER_COMMANDS))
def test_an_unreadable_state_folder_has_its_own_text(
    tmp_path: Path, locked_state: Path, sub: str
) -> None:
    ctx = DbtContext(Path("/x/dbt"), tmp_path, "dev", locked_state)
    with pytest.raises(copy.CopyError) as caught:
        dbt_command(ctx, sub)
    assert caught.value.key == "run.fail.state_unreadable"
    assert str(caught.value) == (
        f"The tool cannot read the production project map in {locked_state}."
    )


def test_run_command_replaces_invalid_utf8_in_the_output(tmp_path: Path) -> None:
    child = (
        "import sys; sys.stdout.buffer.write(b'ok \\xff\\xfe end\\n'); "
        "sys.stderr.buffer.write(b'bad \\xc3(')"
    )
    done = run_command([sys.executable, "-c", child], tmp_path, 30.0)
    assert done == Completed(returncode=0, stdout="ok �� end\n", stderr="bad �(")


_SUBCOMMANDS = "|".join(sorted(DEFER_COMMANDS | {"parse", "debug"}))
# A list that starts with the dbt path (`dbt`, `ctx.dbt`, `str(dbt)`) and a subcommand.
_HAND_BUILT = re.compile(rf'\[\s*(?:str\(\s*)?[\w.]*dbt\s*\)?\s*,\s*"(?:{_SUBCOMMANDS})"')


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ('[str(dbt), "build", "--select", "m"]', True),
        ('[str(ctx.dbt), "parse"]', True),
        ('[dbt, "show", "--inline"]', True),
        ('[ str( dbt ) , "debug"]', True),
        ('[str(dbt), "--version"]', False),
        ('[str(ctx.dbt), sub, *args, "--target", ctx.target]', False),
        ('["git", "status"]', False),
    ],
)
def test_the_hand_built_command_search_finds_what_it_must(line: str, found: bool) -> None:
    assert bool(_HAND_BUILT.search(line)) is found


def test_dbt_commands_with_a_subcommand_are_built_only_in_dbtrun() -> None:
    """Every dbt command line with a subcommand goes through `dbt_command`.

    `dbt --version` is the one exception (setup.py): no target applies to it.
    """
    src = Path(__file__).resolve().parents[3] / "src" / "dbtw"
    files = [p for p in src.rglob("*.py") if p.name != "dbtrun.py"]
    assert len(files) > 1
    offenders = [str(p.relative_to(src)) for p in files if _HAND_BUILT.search(p.read_text())]
    assert offenders == []
