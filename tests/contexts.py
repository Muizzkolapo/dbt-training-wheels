"""Project contexts for tests, read from project maps.

`committed_context` is for a helper or a module constant that only reads the
context: such a helper cannot ask for the `fixture_context` fixture of
`tests/conftest.py`. The project folder is read where it is and is never
written.

A test that builds a project of its own, or edits a fixture copy, cannot use
a committed map as it is: the map must describe the files. `edited_map`
writes the map of such a project, from a committed map with the project's own
models and sources replaced by the ones the test wrote. `context_of` reads a
context from a project folder and a map.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from dbtw.core.context.from_map import context_from_map
from dbtw.core.context.types import ProjectContext
from dbtw.core.projectmap import load_map

FIXTURES = Path(__file__).parent / "fixtures"
PROJECTS = FIXTURES / "projects"
MANIFESTS = FIXTURES / "manifests"


def committed_context(name: str) -> ProjectContext:
    """The context of the fixture project `name`, from `manifests/<name>.json`.

    The committed map stands for the production map too (`production_known`):
    a table that the scripts of the tests read and that no team node writes
    is a raw table. A test of the match by name builds a context with
    `production_known=False`.
    """
    return _known(context_from_map(load_map(PROJECTS / name, MANIFESTS / f"{name}.json")))


def context_of(project: Path, manifest: Path) -> ProjectContext:
    """The context of the project folder `project`, from the map `manifest`, as
    `committed_context` makes it."""
    return _known(context_from_map(load_map(project, manifest)))


def _known(ctx: ProjectContext) -> ProjectContext:
    return dataclasses.replace(ctx, production_known=True)


def context_at(project: Path, name: str) -> ProjectContext:
    """The context of `project`, an unedited copy of the fixture project `name`."""
    return context_of(project, MANIFESTS / f"{name}.json")


def edited_map(
    project: Path,
    base: str,
    *,
    models: Mapping[str, str | None] = {},
    sources: Sequence[tuple[str, str, str]] = (),
    reads: Mapping[str, Sequence[str]] = {},
) -> Path:
    """Write the map of `project`, a project that the test wrote, and return its path.

    The map starts from the committed map of the fixture project `base`, for
    dbt's own macros and metadata. Every node of the base project is removed.
    The map then holds:

    - one model for each entry of `models`: the file path from the project
      root, and the materialization that the project configures for it (None
      when nothing configures it; dbt then resolves `view`);
    - one source for each entry of `sources`: (declaring YAML file, source
      name, table name);
    - for each entry of `reads`, what one model reads: the model name, and
      the names it reads. A name is a model name, or `source_name.table`
      for a source. dbt writes these as `parent_map` and `child_map`.

    The project name is the `name:` of `project/dbt_project.yml`. The test
    must give the models and sources that its files hold, as `dbt parse`
    would find them.
    """
    manifest: dict[str, Any] = json.loads((MANIFESTS / f"{base}.json").read_text("utf-8"))
    old = manifest["metadata"]["project_name"]
    raw = yaml.safe_load((project / "dbt_project.yml").read_text(encoding="utf-8"))
    name = raw["name"]

    def own(unique_id: str) -> bool:
        return unique_id.split(".")[1] == old

    dropped = {uid for uid in (*manifest["nodes"], *manifest["sources"]) if own(uid)}
    manifest["nodes"] = {k: v for k, v in manifest["nodes"].items() if k not in dropped}
    manifest["sources"] = {k: v for k, v in manifest["sources"].items() if k not in dropped}
    for key in ("parent_map", "child_map"):
        manifest[key] = {
            k: [p for p in v if p not in dropped]
            for k, v in manifest[key].items()
            if k not in dropped
        }

    for path, configured in models.items():
        stem = PurePosixPath(path).stem
        unique_id = f"model.{name}.{stem}"
        manifest["nodes"][unique_id] = {
            "unique_id": unique_id,
            "resource_type": "model",
            "package_name": name,
            "name": stem,
            "original_file_path": path,
            "config": {"materialized": configured or "view"},
            "unrendered_config": {} if configured is None else {"materialized": configured},
            "raw_code": "select 1 as id",
            "description": "",
            "columns": {},
            "meta": {},
        }
        manifest["parent_map"][unique_id] = []
        manifest["child_map"][unique_id] = []
    for declared_in, source_name, table in sources:
        unique_id = f"source.{name}.{source_name}.{table}"
        manifest["sources"][unique_id] = {
            "unique_id": unique_id,
            "resource_type": "source",
            "package_name": name,
            "name": table,
            "source_name": source_name,
            "schema": source_name,
            "identifier": table,
            "original_file_path": declared_in,
            "description": "",
            "columns": {},
            "meta": {},
        }
        manifest["parent_map"][unique_id] = []
        manifest["child_map"][unique_id] = []
    for reader, read in reads.items():
        reader_id = f"model.{name}.{reader}"
        for item in read:
            parent_id = f"source.{name}.{item}" if "." in item else f"model.{name}.{item}"
            manifest["parent_map"][reader_id].append(parent_id)
            manifest["child_map"][parent_id].append(reader_id)
    manifest["metadata"]["project_name"] = name

    written = project.parent / f"{project.name}.manifest.json"
    written.write_text(json.dumps(manifest), encoding="utf-8")
    return written
