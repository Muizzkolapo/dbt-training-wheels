"""The team's dbt project as a small typed map, read from `target/manifest.json`.

`dbt parse` writes the manifest. The tool reads the JSON with the standard
library and keeps only the fields that the screens use. It does not import dbt.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml

from dbtw.core import copy
from dbtw.core.prefix import shared_prefix

KNOWN_SCHEMAS: frozenset[str] = frozenset({"https://schemas.getdbt.com/dbt/manifest/v12.json"})

NodeKind = Literal["model", "seed", "source", "test", "exposure", "snapshot"]
PrefixStatus = Literal["shared", "none", "too_few"]

_NODE_KINDS: frozenset[str] = frozenset({"model", "seed", "test", "snapshot"})
# The kinds that dbt writes as a table or a view of their own.
_WRITTEN_KINDS: frozenset[str] = frozenset({"model", "seed", "snapshot"})
# The keys of dbt_project.yml that name the folders of the project, with the
# default of each one.
_PATH_KEYS = (
    ("model-paths", "models"),
    ("seed-paths", "seeds"),
    ("snapshot-paths", "snapshots"),
    ("macro-paths", "macros"),
    ("test-paths", "tests"),
    ("analysis-paths", "analyses"),
)
# The folders where dbt writes its own output. A project path that holds one of
# them (`model-paths: ["."]`) must not read dbt's output as a change.
_OUTPUT_DEFAULTS = ("target", "logs", "dbt_packages")
# The keys that name one output folder, with the default of each one.
_OUTPUT_KEYS = (("target-path", "target"), ("packages-install-path", "dbt_packages"))
_STALE_FILES = ("dbt_project.yml", "packages.yml")


class UnknownManifestSchemaError(copy.CopyError, ValueError):
    """The manifest was written by a dbt version whose schema the tool does not know."""

    def __init__(self, version: str) -> None:
        super().__init__("map.fail.schema", version=version)
        self.version = version


class BadPathsError(copy.CopyError, ValueError):
    """A path setting of dbt_project.yml is not a list of folder names."""

    def __init__(self, setting: str) -> None:
        super().__init__("setup.fail.bad_paths", setting=setting)
        self.setting = setting


@dataclass(frozen=True, slots=True)
class Column:
    name: str
    description: str


@dataclass(frozen=True, slots=True)
class Node:
    unique_id: str
    kind: NodeKind
    name: str
    path: str | None
    folder: str | None
    materialized: str | None
    description: str
    columns: tuple[Column, ...]
    owner: str | None
    parents: tuple[str, ...]
    children: tuple[str, ...]
    # What a generic test checks, from its `test_metadata`, `column_name` and
    # `attached_node`. None for a node that is not a test, and for a part that
    # dbt does not write (a singular test has no `test_metadata`).
    test_name: str | None
    test_namespace: str | None
    test_column: str | None
    attached_to: str | None
    # The `materialized` that the project set for the node, from dbt's
    # `unrendered_config`. `materialized` above is what dbt resolved, which is
    # `view` for a node that no file configured. None when nothing set it.
    configured_materialized: str | None
    # The source block name and the YAML file that declares the source. Both are
    # None for a node that is not a source.
    source_name: str | None
    declared_in: str | None
    # The SQL the file holds, as written (dbt's `raw_code`). "" for a source and
    # an exposure, which hold none.
    raw_code: str
    # The relation that a source reads from: dbt's `schema` and `identifier`.
    # The identifier is the table name when the source sets none. Both are None
    # for a node that is not a source.
    schema: str | None
    identifier: str | None
    # Where dbt writes a model, a seed or a snapshot: dbt's `database`,
    # `schema` and `alias` for the target of the parse. The database is ""
    # for an adapter that has none. None for another kind, and for a node
    # that dbt wrote with no schema.
    relation: tuple[str, str, str] | None
    # The database that a source reads from: dbt's `database`, which dbt
    # fills from the target when the source declares none. "" for an adapter
    # that has none, and for a node that is not a source (issue #73).
    database: str = ""
    # The YAML file that describes a model: dbt's `patch_path`, from the
    # project root, with the "<project>://" in front of it taken off. None
    # when no YAML file names the model, and for another kind (issue #102).
    documented_in: str | None = None


@dataclass(frozen=True, slots=True)
class Folder:
    path: str
    purpose: str | None
    materialized: str | None
    models: tuple[str, ...]
    # The name prefix that each model of the folder has (`shared_prefix`).
    prefix: str | None
    # "shared": `prefix` is set. "too_few": the folder has one model, which is
    # not enough to know a prefix. "none": no model, or the models share none.
    prefix_status: PrefixStatus


@dataclass(frozen=True, slots=True)
class ProjectPaths:
    """The folders that dbt reads, from dbt_project.yml, as POSIX paths from the root."""

    models: tuple[str, ...]
    seeds: tuple[str, ...]
    snapshots: tuple[str, ...]
    macros: tuple[str, ...]
    tests: tuple[str, ...]
    analyses: tuple[str, ...]
    # The folders of dbt's own output: `target`, `logs`, `dbt_packages` and the
    # folders that `target-path` and `packages-install-path` name.
    outputs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProjectMap:
    root: Path
    project_name: str
    nodes: Mapping[str, Node]
    folders: tuple[Folder, ...]
    readme: str | None
    parsed_at: float
    paths: ProjectPaths
    # The dbt packages that the project can call, sorted: the `package_name`
    # of each macro in the manifest. dbt writes the macros of every installed
    # package into the manifest, and `dbt parse` refuses a packages.yml whose
    # packages are not installed. So a package here is one that a test in the
    # project can use, which packages.yml alone does not tell.
    packages: tuple[str, ...]
    # The folders of the .yml files of the data tests of the project that
    # dbt_project.yml turns off (`enabled: false`), from the manifest's
    # `disabled` list, sorted (issue #78).
    disabled_test_folders: tuple[str, ...] = ()


def project_paths(project_config: Mapping[str, Any]) -> ProjectPaths:
    """The folder settings of a project, and the folders of dbt's own output.

    A key that is not in the file gets the dbt default. A value that is not a
    list of strings raises `BadPathsError`: dbt refuses it too.
    """
    found: list[tuple[str, ...]] = []
    for key, default in _PATH_KEYS:
        value = project_config.get(key, [default])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise BadPathsError(key)
        found.append(tuple(PurePosixPath(v).as_posix() for v in value))
    models, seeds, snapshots, macros, tests, analyses = found
    outputs: list[str] = list(_OUTPUT_DEFAULTS)
    for key, default in _OUTPUT_KEYS:
        value = project_config.get(key, default)
        if not isinstance(value, str):
            raise BadPathsError(key)
        folder = PurePosixPath(value).as_posix()
        if folder not in outputs:
            outputs.append(folder)
    # dbt reads DBT_TARGET_PATH before target-path (issue #96).
    variable = os.environ.get("DBT_TARGET_PATH", "").strip()
    if variable and PurePosixPath(variable).as_posix() not in outputs:
        outputs.append(PurePosixPath(variable).as_posix())
    return ProjectPaths(
        models=models,
        seeds=seeds,
        snapshots=snapshots,
        macros=macros,
        tests=tests,
        analyses=analyses,
        outputs=tuple(outputs),
    )


def load_map(root: Path, manifest_path: Path) -> ProjectMap:
    """Read the manifest at `manifest_path` for the project at `root`."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    metadata = manifest["metadata"]
    version = metadata["dbt_schema_version"]
    if version not in KNOWN_SCHEMAS:
        raise UnknownManifestSchemaError(version)
    project_name: str = metadata["project_name"]
    parent_map: Mapping[str, list[str]] = manifest["parent_map"]
    child_map: Mapping[str, list[str]] = manifest["child_map"]

    nodes: dict[str, Node] = {}
    for unique_id, raw in manifest["nodes"].items():
        if raw["resource_type"] in _NODE_KINDS:
            nodes[unique_id] = _node(unique_id, raw, parent_map, child_map)
    for unique_id, raw in manifest["sources"].items():
        nodes[unique_id] = _node(unique_id, raw, parent_map, child_map, kind="source")
    for unique_id, raw in manifest["exposures"].items():
        nodes[unique_id] = _node(unique_id, raw, parent_map, child_map, kind="exposure")

    readme_path = root / "README.md"
    readme = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else None
    project_file = root / "dbt_project.yml"
    project_config: Mapping[str, Any] = (
        yaml.safe_load(project_file.read_text(encoding="utf-8")) or {}
    )
    paths = project_paths(project_config)
    return ProjectMap(
        root=root,
        project_name=project_name,
        nodes=nodes,
        folders=_folders(nodes, project_name, project_config, paths, readme),
        readme=readme,
        parsed_at=manifest_path.stat().st_mtime,
        paths=paths,
        packages=tuple(sorted({macro["package_name"] for macro in manifest["macros"].values()})),
        disabled_test_folders=tuple(
            sorted(
                {
                    PurePosixPath(raw["original_file_path"]).parent.as_posix()
                    for found in (manifest.get("disabled") or {}).values()
                    for raw in found
                    if raw.get("resource_type") == "test"
                    and raw.get("package_name") == project_name
                    and raw.get("original_file_path")
                }
            )
        ),
    )


def _node(
    unique_id: str,
    raw: Mapping[str, Any],
    parent_map: Mapping[str, list[str]],
    child_map: Mapping[str, list[str]],
    kind: NodeKind | None = None,
) -> Node:
    resolved: NodeKind = kind if kind is not None else raw["resource_type"]
    located = resolved not in ("source", "exposure")
    path = raw["original_file_path"] if located else None
    folder = PurePosixPath(path).parent.as_posix() if path is not None else None
    if resolved == "exposure":
        owner = (raw.get("owner") or {}).get("name")
    else:
        owner = (raw.get("meta") or {}).get("owner")
    is_test = resolved == "test"
    metadata: Mapping[str, Any] = (raw.get("test_metadata") or {}) if is_test else {}
    return Node(
        unique_id=unique_id,
        kind=resolved,
        name=raw["name"],
        path=path,
        folder=folder,
        materialized=(raw.get("config") or {}).get("materialized"),
        description=raw.get("description") or "",
        columns=tuple(
            Column(name=c["name"], description=c.get("description") or "")
            for c in (raw.get("columns") or {}).values()
        ),
        owner=owner,
        parents=tuple(parent_map.get(unique_id, ())),
        children=tuple(child_map.get(unique_id, ())),
        test_name=metadata.get("name"),
        test_namespace=metadata.get("namespace"),
        test_column=raw.get("column_name") if is_test else None,
        attached_to=raw.get("attached_node") if is_test else None,
        configured_materialized=(raw.get("unrendered_config") or {}).get("materialized"),
        source_name=raw["source_name"] if resolved == "source" else None,
        declared_in=raw["original_file_path"] if resolved == "source" else None,
        raw_code=raw["raw_code"] if located else "",
        schema=raw["schema"] if resolved == "source" else None,
        identifier=(raw.get("identifier") or raw["name"]) if resolved == "source" else None,
        relation=_relation(raw) if resolved in _WRITTEN_KINDS else None,
        database=(raw.get("database") or "") if resolved == "source" else "",
        documented_in=_patch_file(raw) if resolved == "model" else None,
    )


def _patch_file(raw: Mapping[str, Any]) -> str | None:
    """The YAML file of dbt's `patch_path`, from the project root, or None.

    dbt writes `patch_path` as "<project>://<path>". A model of a package has
    the name of the package there, and its path is from the package root.
    """
    patch = raw.get("patch_path")
    if not isinstance(patch, str) or "://" not in patch:
        return None
    return patch.split("://", 1)[1] or None


def _relation(raw: Mapping[str, Any]) -> tuple[str, str, str] | None:
    schema = raw.get("schema")
    if not schema:
        return None
    return (raw.get("database") or "", schema, raw.get("alias") or raw["name"])


def _folders(
    nodes: Mapping[str, Node],
    project_name: str,
    project_config: Mapping[str, Any],
    paths: ProjectPaths,
    readme: str | None,
) -> tuple[Folder, ...]:
    by_folder: dict[str, list[Node]] = {}
    for node in nodes.values():
        # A node of a dbt package has a path in its package, not in this
        # project: `models/nft/nft_trades.sql` of a package is no folder of
        # the team (issue #77).
        own = node.unique_id.split(".")[1] == project_name
        if own and node.kind in ("model", "seed") and node.folder is not None:
            by_folder.setdefault(node.folder, []).append(node)
    folders: list[Folder] = []
    for path in sorted(by_folder):
        members = sorted(by_folder[path], key=lambda n: n.unique_id)
        kinds = {n.materialized for n in members}
        purpose = _purpose_from_project(path, project_name, project_config, paths)
        if purpose is None and readme is not None:
            purpose = _purpose_from_readme(path, readme)
        names = [n.name for n in members if n.kind == "model"]
        prefix = shared_prefix(names)
        prefix_status: PrefixStatus = (
            "shared" if prefix is not None else "too_few" if len(names) == 1 else "none"
        )
        folders.append(
            Folder(
                path=path,
                purpose=purpose,
                materialized=kinds.pop() if len(kinds) == 1 else None,
                models=tuple(n.unique_id for n in members),
                prefix=prefix,
                prefix_status=prefix_status,
            )
        )
    return tuple(folders)


def _purpose_from_project(
    folder: str, project_name: str, project_config: Mapping[str, Any], paths: ProjectPaths
) -> str | None:
    """The `meta.description` of the nearest folder level in dbt_project.yml.

    The folder is read under the model path or seed path that holds it: the
    folder `transform/staging` with `model-paths: ["transform"]` is the level
    `models: <project>: staging:`. When two paths hold the folder, the longer
    path is used. A folder under no such path has no purpose in the file.

    dbt reads a folder config as `+meta:` or as `meta:`. The nearest level
    with a description wins. At one level, `+meta` wins over `meta`.
    """
    parts = PurePosixPath(folder).parts
    holders = [
        (len(root_parts), resource)
        for resource, roots in (("models", paths.models), ("seeds", paths.seeds))
        for root in roots
        if parts[: len(root_parts := PurePosixPath(root).parts)] == root_parts
    ]
    if not holders:
        return None
    depth, resource = max(holders)
    rest = parts[depth:]
    level = (project_config.get(resource) or {}).get(project_name)
    found: str | None = None
    for part in [None, *rest]:
        if part is not None:
            level = level.get(part) if isinstance(level, dict) else None
        if not isinstance(level, dict):
            break
        for key in ("meta", "+meta"):
            meta = level.get(key)
            if isinstance(meta, dict) and meta.get("description"):
                found = str(meta["description"])
    return found


def _purpose_from_readme(folder: str, readme: str) -> str | None:
    """The first paragraph under the `##` heading that names the folder."""
    wanted = PurePosixPath(folder).name.lower()
    lines = readme.splitlines()
    for index, line in enumerate(lines):
        match = re.fullmatch(r"##\s+(.*?)\s*#*\s*", line)
        if match is None or match.group(1).strip().lower() != wanted:
            continue
        paragraph: list[str] = []
        for body in lines[index + 1 :]:
            if body.startswith("#"):
                break
            if body.strip():
                paragraph.append(body.strip())
            elif paragraph:
                break
        return " ".join(paragraph) or None
    return None


_NOT_PROJECT_FOLDERS = frozenset({".venv", "venv", "node_modules"})


def is_stale(project_map: ProjectMap) -> bool:
    """True when a project file changed after dbt wrote the manifest.

    The walk does not enter dot-folders (`.git`), environment folders or the
    output folders of dbt, so a git command does not make the map stale.
    """
    root = project_map.root
    paths = project_map.paths
    outputs = [PurePosixPath(folder).parts for folder in paths.outputs]
    parsed_at = project_map.parsed_at

    def is_output(path: Path) -> bool:
        parts = path.relative_to(root).parts
        return any(parts[: len(folder)] == folder for folder in outputs)

    def is_newer(path: Path) -> bool:
        return path.is_file() and path.stat().st_mtime > parsed_at

    if any(is_newer(root / name) for name in _STALE_FILES):
        return True
    for directory in (
        *paths.models,
        *paths.seeds,
        *paths.snapshots,
        *paths.macros,
        *paths.tests,
        *paths.analyses,
    ):
        for current, folders, files in os.walk(root / directory):
            here = Path(current)
            folders[:] = [
                name
                for name in folders
                if not name.startswith(".")
                and name not in _NOT_PROJECT_FOLDERS
                and not is_output(here / name)
            ]
            if is_output(here):
                continue
            if any(is_newer(here / name) for name in files):
                return True
    return False


def tests_on(project_map: ProjectMap, unique_id: str) -> tuple[Node, ...]:
    """The tests that dbt runs on the node `unique_id`."""
    node = project_map.nodes[unique_id]
    return tuple(
        child
        for child_id in node.children
        if (child := project_map.nodes.get(child_id)) is not None and child.kind == "test"
    )


def chain_to_exposure(project_map: ProjectMap) -> tuple[Node, ...]:
    """One path from a source to an exposure, in source-to-end order.

    At each step back, the first parent by name. Seeds are not followed.

    With no exposure, the path ends at the first model (by name) that has no
    model children.
    """
    nodes = project_map.nodes
    exposures = sorted((n for n in nodes.values() if n.kind == "exposure"), key=lambda n: n.name)
    if exposures:
        end = exposures[0]
    else:
        leaves = sorted(
            (
                n
                for n in nodes.values()
                if n.kind == "model"
                and not any(nodes[c].kind == "model" for c in n.children if c in nodes)
            ),
            key=lambda n: n.name,
        )
        if not leaves:
            return ()
        end = leaves[0]
    chain = [end]
    current = end
    while True:
        parents = sorted(
            (
                nodes[p]
                for p in current.parents
                if p in nodes and nodes[p].kind in ("model", "source", "snapshot")
            ),
            key=lambda n: n.name,
        )
        if not parents:
            break
        current = parents[0]
        chain.append(current)
    return tuple(reversed(chain))
