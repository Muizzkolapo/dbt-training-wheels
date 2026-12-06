"""Suite-wide fixtures.

One rule lives here because it holds for every test: no test reads or writes
the reader's own state directory. `dbtw` keeps a record of which dbt words it
has explained (`dbtw.core.progress`) under `XDG_STATE_HOME`, falling back to
`~/.local/state`. A test that converts through the CLI or the walk without
redirecting it wrote the user's real record -- and two runs of the suite at
once changed each other's reports, which is how this was found.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.fake_dbt import FakeDbt, install_fake_dbt

from dbtw.core.context.from_map import context_from_map
from dbtw.core.context.types import ProjectContext
from dbtw.core.projectmap import load_map

_FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def guide_project(tmp_path: Path) -> Path:
    """A copy of the `guide_shop` dbt project, so a test can edit its files."""
    dest = tmp_path / "guide_shop"
    shutil.copytree(_FIXTURES / "projects" / "guide_shop", dest)
    return dest


@pytest.fixture
def guide_manifest(tmp_path: Path) -> Path:
    """A copy of the committed project map of `guide_shop`, with no model `patch_path`.

    The project describes the models of each folder in one .yml file, so the
    .yml entry of a new model would go into that file (issue #102). The
    guide tests read the files of a new model by their own names, so this
    map does not say which file describes a model. The tests of the team's
    file put the `patch_path` back (`test_guide_add_files`).
    """
    dest = tmp_path / "guide_shop_manifest.json"
    data = json.loads((_FIXTURES / "manifests" / "guide_shop.json").read_text(encoding="utf-8"))
    for node in data["nodes"].values():
        if node.get("resource_type") == "model":
            node["patch_path"] = None
    dest.write_text(json.dumps(data), encoding="utf-8")
    return dest


@pytest.fixture
def fixture_context(tmp_path: Path) -> Callable[[str], ProjectContext]:
    """The context of a fixture project, read from its committed project map.

    Call it with the folder name of a project in `tests/fixtures/projects`. The
    project folder and its map are copied into this test's temporary folder, so
    a test can edit the copy. A helper or a module constant that only reads
    the context uses `tests.contexts.committed_context` instead.
    """

    def build(name: str) -> ProjectContext:
        project = tmp_path / "fixture_projects" / name
        shutil.copytree(_FIXTURES / "projects" / name, project)
        manifest = tmp_path / "fixture_projects" / f"{name}.manifest.json"
        shutil.copyfile(_FIXTURES / "manifests" / f"{name}.json", manifest)
        return context_from_map(load_map(project, manifest))

    return build


@pytest.fixture
def fake_dbt(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> FakeDbt:
    """A fake dbt in place of the real one for the CLI and `Session`.

    See `tests.fake_dbt.install_fake_dbt`. A test can set `parse`, `version`
    or `maps` on the returned fake. Its files are outside `tmp_path`, because
    some tests list every file in `tmp_path`.
    """
    return install_fake_dbt(monkeypatch, tmp_path_factory.mktemp("fake-dbt"))


@pytest.fixture(autouse=True)
def _own_state_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the record at this test's own temporary directory.

    Per test rather than per session, so one test's record cannot fold the
    words of the next. A test that sets `XDG_STATE_HOME` itself still wins:
    its `monkeypatch.setenv` runs after this one.
    """
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip the tests marked `dbt` when the `dbt` extra is not installed."""
    if importlib.util.find_spec("dbt") is not None:
        return
    skip = pytest.mark.skip(reason="needs the dbt extra")
    for item in items:
        if item.get_closest_marker("dbt") is not None:
            item.add_marker(skip)
