"""Every CLI test runs against the fake dbt, never a real one.

`dbtw convert` and `dbtw web <sql>` get the project context from `dbt parse`
(`load_context`), and `dbt parse` writes `target/manifest.json` into the
project. Several test modules name the committed fixture project in a module
constant `PROJECT`. `_project_copy` points that constant at a copy for the
test, so that no test writes into `tests/fixtures`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from tests.fake_dbt import PROJECTS, FakeDbt


@pytest.fixture(autouse=True)
def _cli_fake_dbt(fake_dbt: FakeDbt) -> FakeDbt:
    return fake_dbt


@pytest.fixture(autouse=True)
def _project_copy(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Outside `tmp_path`: many tests write the conversion into `tmp_path` and
    # list every file in it.
    committed = getattr(request.module, "PROJECT", None)
    if not isinstance(committed, Path) or committed.parent != PROJECTS:
        return
    copied = tmp_path_factory.mktemp("fixture-project") / committed.name
    shutil.copytree(committed, copied)
    monkeypatch.setattr(request.module, "PROJECT", copied)
