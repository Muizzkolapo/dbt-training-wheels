"""The suite skips the tests marked `dbt` when dbt is not installed, and only those.

The hook is called directly with stand-in items, because the real suite runs
with dbt installed and so never takes the skip path.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

_CONFTEST = Path(__file__).parents[1] / "conftest.py"


def _suite_conftest() -> ModuleType:
    spec = importlib.util.spec_from_file_location("suite_conftest", _CONFTEST)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Item:
    """The parts of a `pytest.Item` that the hook reads and writes."""

    def __init__(self, *, marked: bool, keywords: dict[str, Any]) -> None:
        self.marked = marked
        self.keywords = keywords
        self.added: list[pytest.MarkDecorator] = []

    def get_closest_marker(self, name: str) -> object | None:
        return object() if self.marked and name == "dbt" else None

    def add_marker(self, marker: pytest.MarkDecorator) -> None:
        self.added.append(marker)


def test_without_dbt_only_marked_tests_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    conftest = _suite_conftest()
    monkeypatch.setattr(conftest.importlib.util, "find_spec", lambda name: None)
    marked = _Item(marked=True, keywords={"dbt": True})
    # A parametrize id or a node name can put "dbt" in the keywords with no marker.
    named = _Item(marked=False, keywords={"dbt": True, "test_x[dbt]": True})
    plain = _Item(marked=False, keywords={})
    conftest.pytest_collection_modifyitems([marked, named, plain])
    assert [m.name for m in marked.added] == ["skip"]
    assert named.added == []
    assert plain.added == []


def test_with_dbt_nothing_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    conftest = _suite_conftest()
    monkeypatch.setattr(conftest.importlib.util, "find_spec", lambda name: object())
    marked = _Item(marked=True, keywords={"dbt": True})
    conftest.pytest_collection_modifyitems([marked])
    assert marked.added == []
