"""A fake dbt for unit tests, so that no unit test starts a real dbt process.

`load_context` runs `dbt --version` and `dbt parse` and then reads
`target/manifest.json`. `FakeDbt` answers those two commands. For `parse` it
copies the committed project map of the fixture project that has the same
`name:` in dbt_project.yml into the project's `target/` folder, as a real
`dbt parse` writes it there. A test that built or edited a project gives the
map of that project in `FakeDbt.maps` (see `tests.contexts.edited_map`). A
project with no map makes the fake parse fail, as a real dbt fails on a
project that it cannot read.

The fake never writes into `tests/fixtures`: a test must hand it a copy of a
fixture project.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from dbtw.core.dbtrun import Completed

FIXTURES = Path(__file__).parent / "fixtures"
PROJECTS = FIXTURES / "projects"
MANIFESTS = FIXTURES / "manifests"
VERSION_OUT = "Core:\n  - installed: 1.10.15\n  - latest:    1.10.15\n"


def _project_name(project: Path) -> str | None:
    raw = yaml.safe_load((project / "dbt_project.yml").read_text(encoding="utf-8"))
    name = raw.get("name") if isinstance(raw, dict) else None
    return name if isinstance(name, str) else None


def committed_manifest(project: Path) -> Path | None:
    """The committed map of the fixture project that has the name of `project`."""
    name = _project_name(project)
    for fixture in sorted(PROJECTS.iterdir()):
        if (fixture / "dbt_project.yml").is_file() and _project_name(fixture) == name:
            manifest = MANIFESTS / f"{fixture.name}.json"
            return manifest if manifest.is_file() else None
    return None


def profile_names() -> tuple[str, ...]:
    """Every profile name that a fixture project uses."""
    names: set[str] = set()
    for fixture in PROJECTS.iterdir():
        project_file = fixture / "dbt_project.yml"
        if not project_file.is_file():
            continue
        raw = yaml.safe_load(project_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("profile"), str):
            names.add(raw["profile"])
    return tuple(sorted(names))


def write_profiles(folder: Path) -> Path:
    """A profiles.yml in `folder` with a `dev` target for every fixture profile."""
    folder.mkdir(parents=True, exist_ok=True)
    profiles = {
        name: {
            "target": "dev",
            "outputs": {"dev": {"type": "duckdb", "path": ":memory:", "schema": "main"}},
        }
        for name in profile_names()
    }
    path = folder / "profiles.yml"
    path.write_text(yaml.safe_dump(profiles), encoding="utf-8")
    return path


@dataclass
class FakeDbt:
    """A `Runner` that answers `dbt --version` and `dbt parse`.

    `parse` replaces the answer to `dbt parse`: a non-zero code is returned
    as it is and writes no map. `version` replaces what `dbt --version` prints.
    """

    parse: Completed | None = None
    version: str = VERSION_OUT
    calls: list[list[str]] = field(default_factory=list[list[str]])
    # The map to write for a project folder, in place of the committed map.
    maps: dict[Path, Path] = field(default_factory=dict[Path, Path])

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> Completed:
        command = list(args)
        self.calls.append(command)
        if command[1:] == ["--version"]:
            return Completed(0, self.version, "")
        if len(command) > 1 and command[1] == "parse":
            return self._parse(cwd)
        raise AssertionError(f"the fake dbt cannot run {command}")

    def _parse(self, project: Path) -> Completed:
        if self.parse is not None and self.parse.returncode != 0:
            return self.parse
        if project.resolve().is_relative_to(FIXTURES.resolve()):
            raise AssertionError(
                f"the fake dbt does not write into the committed fixtures: {project}"
            )
        manifest = self.maps.get(project) or committed_manifest(project)
        if manifest is None:
            return Completed(
                2, "", f"Parsing Error\n  the fake dbt has no project map for {project}"
            )
        (project / "target").mkdir(exist_ok=True)
        shutil.copyfile(manifest, project / "target" / "manifest.json")
        return self.parse or Completed(0, "", "")


def install_fake_dbt(monkeypatch: pytest.MonkeyPatch, folder: Path) -> FakeDbt:
    """Put `FakeDbt` in place of the real dbt for the CLI and `Session`.

    `dbtw convert` and the default project reader of `Session` call
    `load_context` with `run_command` and `os.environ`.
    This puts a `dbt` file first on PATH (the fake never runs it), points
    `DBT_PROFILES_DIR` at a profiles.yml with a `dev` target for every fixture
    profile, and replaces `run_command` in both modules. `folder` holds
    the `dbt` file and the profiles.yml.
    """
    bin_dir = folder / "fake-dbt-bin"
    bin_dir.mkdir(parents=True)
    stub = bin_dir / "dbt"
    stub.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)
    monkeypatch.setenv("DBT_PROFILES_DIR", str(write_profiles(folder / "fake-dbt-profiles").parent))
    fake = FakeDbt()
    monkeypatch.setattr("dbtw.cli.main.run_command", fake)
    monkeypatch.setattr("dbtw.web.state.run_command", fake)
    return fake


def parsed(project: Path) -> Path:
    """Write the committed map into `project/target/`, as an earlier `dbt parse` left it.

    A real project that a team works in has been parsed before. A test that
    compares the bytes of a project before and after a command starts from
    such a project, so the parse that the command runs changes no byte.
    """
    manifest = committed_manifest(project)
    if manifest is None:
        raise AssertionError(f"no committed map for {project}")
    (project / "target").mkdir(exist_ok=True)
    shutil.copyfile(manifest, project / "target" / "manifest.json")
    return project
