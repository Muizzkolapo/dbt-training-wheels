"""The folders where the project turns its data tests off (issue #78)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.contexts import MANIFESTS, PROJECTS

from dbtw.core.context.from_map import context_from_map
from dbtw.core.projectmap import load_map


def _disabled(tmp_path: Path, *paths: str, base: str = "jaffle_shop") -> Path:
    manifest = json.loads((MANIFESTS / f"{base}.json").read_text(encoding="utf-8"))
    project = manifest["metadata"]["project_name"]
    manifest["disabled"] = {
        f"test.{project}.off_{index}": [
            {
                "resource_type": "test",
                "package_name": project,
                "original_file_path": path,
                "name": f"off_{index}",
            }
        ]
        for index, path in enumerate(paths)
    }
    written = tmp_path / "manifest.json"
    written.write_text(json.dumps(manifest), encoding="utf-8")
    return written


def test_a_folder_with_only_disabled_tests_has_its_tests_off(tmp_path: Path) -> None:
    project_map = load_map(PROJECTS / "jaffle_shop", _disabled(tmp_path, "models/marts/_m.yml"))
    assert project_map.disabled_test_folders == ("models/marts",)
    assert context_from_map(project_map).tests_off == ("models/marts",)


def test_a_folder_with_an_enabled_test_too_is_not_off(tmp_path: Path) -> None:
    plain = load_map(PROJECTS / "guide_shop", MANIFESTS / "guide_shop.json")
    enabled = sorted({n.folder for n in plain.nodes.values() if n.kind == "test" and n.folder})
    assert enabled, "the fixture has tests"
    off = _disabled(tmp_path, f"{enabled[0]}/x.yml", base="guide_shop")
    project_map = load_map(PROJECTS / "guide_shop", off)
    assert project_map.disabled_test_folders == (enabled[0],)
    assert context_from_map(project_map).tests_off == ()
