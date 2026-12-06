"""Builds a ProjectContext from dbt's project map.

The map comes from the manifest that `dbt parse` wrote. The manifest holds the
models, the sources and the materialization that the project set. One fact is
not in the manifest: the `vars:` of dbt_project.yml. This module reads that
file for the vars, and for whether `model-paths` is set.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml

from dbtw.core.context.detections import materialization_detection, prefix_detection
from dbtw.core.context.types import (
    Detection,
    FolderKind,
    LayerInfo,
    ModelInfo,
    NotADbtProjectError,
    ProjectContext,
    SourceInfo,
    TeamRelation,
)
from dbtw.core.projectmap import Node, ProjectMap, tests_on
from dbtw.core.rules import detect_rules

_ROOT_LAYER = "root"


def context_from_map(
    project_map: ProjectMap, production: ProjectMap | None = None
) -> ProjectContext:
    """The context of the project that `project_map` describes.

    `production` is the production map of the team, when the tool has it. Its
    relations are the tables that a person names in a script
    (`team_relations`).
    """
    project_file = project_map.root / "dbt_project.yml"
    raw = yaml.safe_load(project_file.read_text(encoding="utf-8"))
    model_paths = project_map.paths.models
    detections: list[Detection] = [
        Detection(
            key="project.model_paths",
            label="Folders that hold models",
            status="detected",
            value=", ".join(model_paths),
            evidence=(
                "model-paths in dbt_project.yml"
                if "model-paths" in raw
                else "dbt default ('models') — model-paths key absent"
            ),
        )
    ]

    placed, layers, layer_detections, folder_kinds, clean_up_sources = _layout(
        project_map, model_paths
    )
    detections.extend(layer_detections)

    return ProjectContext(
        root=project_map.root,
        project_name=project_map.project_name,
        model_paths=model_paths,
        layers=tuple(layers),
        existing_models=tuple(
            _model_info(project_map, node, path, layer_path)
            for _, node, path, layer_path, _name in placed
        ),
        existing_sources=_sources(project_map),
        vars_declared=_vars_declared(raw, project_file.parent),
        detections=tuple(detections),
        folder_kinds=folder_kinds,
        clean_up_sources=clean_up_sources,
        seed_paths=project_map.paths.seeds,
        test_paths=project_map.paths.tests,
        existing_seeds=tuple(
            sorted(
                node.name
                for node in project_map.nodes.values()
                if node.kind == "seed" and is_own(project_map, node)
            )
        ),
        packages=project_map.packages,
        source_keys=_source_keys(project_map),
        model_keys=_model_keys(project_map),
        key_rule_folders=tuple(
            sorted(
                rule.folder
                for rule in detect_rules(project_map)
                if rule.kind == "key_tests" and rule.folder is not None
            )
        ),
        team_relations=team_relations(project_map, production),
        production_known=production is not None,
        test_key=team_test_key(project_map.root, model_paths),
        tests_off=tuple(
            sorted(
                set(project_map.disabled_test_folders)
                - {
                    node.folder
                    for node in project_map.nodes.values()
                    if node.kind == "test" and node.folder and is_own(project_map, node)
                }
            )
        ),
        package_sources=_sources(project_map, own=False),
        package_models=tuple(
            sorted(
                {
                    node.name
                    for node in project_map.nodes.values()
                    if node.kind == "model" and not is_own(project_map, node)
                }
            )
        ),
    )


_DATA_TESTS = re.compile(r"^\s*data_tests:", re.MULTILINE)
_TESTS = re.compile(r"^\s*tests:", re.MULTILINE)


def team_test_key(root: Path, model_paths: Sequence[str]) -> Literal["tests", "data_tests"]:
    """The key of the data tests in the .yml files of the team (issue #78).

    "data_tests" when the .yml files in the model folders use it more often
    than "tests", else "tests". dbt 1.8 added "data_tests" and warns that
    "tests" is old. A team that moved to the new key gets new files with it.
    A file that the tool cannot read counts for neither key.
    """
    new = old = 0
    for folder in model_paths:
        base = root / folder
        if not base.is_dir():
            continue
        for path in (*base.rglob("*.yml"), *base.rglob("*.yaml")):
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new += len(_DATA_TESTS.findall(text))
            old += len(_TESTS.findall(text))
    return "data_tests" if new > old else "tests"


def team_relations(
    project_map: ProjectMap, production: ProjectMap | None = None
) -> tuple[TeamRelation, ...]:
    """The table of each model and seed of this project, in production and in the target.

    Only nodes that `project_map` also has: a node that the team removed since
    the production run is not a node that `ref()` can name. Each relation once,
    sorted.
    """
    own = {
        node.name: node.kind
        for node in project_map.nodes.values()
        if node.kind in ("model", "seed") and is_own(project_map, node)
    }
    found: set[TeamRelation] = set()
    for source_map in (project_map, production):
        if source_map is None:
            continue
        for node in source_map.nodes.values():
            if node.relation is None or own.get(node.name) != node.kind:
                continue
            if node.kind not in ("model", "seed") or not is_own(source_map, node):
                continue
            database, schema, alias = node.relation
            kind = "model" if node.kind == "model" else "seed"
            found.add(TeamRelation(database, schema, alias, kind, node.name))
    return tuple(sorted(found, key=lambda r: (r.schema, r.alias, r.database, r.name)))


def folder_kinds(project_map: ProjectMap) -> dict[str, FolderKind]:
    """The kind of each team folder of `project_map`, by folder path.

    This is the one rule for the kind of a folder. `context_from_map` and the
    guide tour both use it.
    """
    _placed, _layers, _detections, kinds, _sources = _layout(project_map, project_map.paths.models)
    return dict(kinds)


_Placed = tuple[str, Node, str, str, str]


def _layout(
    project_map: ProjectMap, model_paths: tuple[str, ...]
) -> tuple[
    list[_Placed],
    list[LayerInfo],
    list[Detection],
    tuple[tuple[str, FolderKind], ...],
    tuple[tuple[str, str], ...],
]:
    """The team folders of the project, each with its kind and its models.

    The kind of a folder comes from the first folder below a model-path
    (`_folder_kinds`). A clean-up folder stays whole: its sub-folders are
    one for each source, and placement reads them from `clean_up_sources`
    (spec 6.6.2). A middle or end folder is split into the folders that
    hold its models (`models/marts/marketing`), each with the kind of the
    folder above it. A new end model goes where the team keeps its end
    models, not in the folder above them (spec 6.6.3, persona round after
    S4, finding 5). Each such folder has its own prefix and materialization,
    from its own models (spec 6.6.4, 6.6.5).

    Returns the models as `_placed_models` does, with their split folder,
    the folders, their detections, the kind of each folder, and the source
    of each clean-up folder.
    """
    first = _domain_split(project_map, _placed_models(project_map, model_paths))
    top, _top_detections = _build_layers(first)
    top_kinds, clean_up_sources = _folder_kinds(project_map, first, top)
    kind_of = dict(top_kinds)
    placed: list[_Placed] = []
    split_kind: dict[str, FolderKind] = {}
    for model_path, node, path, layer_path, name in first:
        kind = kind_of[layer_path]
        if kind != "clean_up":
            layer_path = PurePosixPath(path).parent.as_posix()
            name = _ROOT_LAYER if layer_path == model_path else PurePosixPath(layer_path).name
        split_kind[layer_path] = kind
        placed.append((model_path, node, path, layer_path, name))
    layers, detections = _build_layers(placed)
    kinds: list[tuple[str, FolderKind]] = [(layer.path, split_kind[layer.path]) for layer in layers]
    return placed, layers, detections, tuple(sorted(kinds)), clean_up_sources


def is_own(project_map: ProjectMap, node: Node) -> bool:
    """True for a node of this project; the manifest also lists package nodes."""
    return node.unique_id.split(".")[1] == project_map.project_name


def _placed_models(project_map: ProjectMap, model_paths: tuple[str, ...]) -> list[_Placed]:
    """Each model as (model path, node, file path, layer path, layer name), in file-path order.

    A layer is its path: two model-paths can each hold a folder with one name
    (`models/staging`, `other/staging`), and each has a root. The name is the
    first folder below the model-path, or "root" for a model directly in it.
    """
    placed: list[tuple[tuple[int, tuple[str, ...]], tuple[str, Node, str, str, str]]] = []
    for node in project_map.nodes.values():
        if node.kind != "model" or node.path is None or not is_own(project_map, node):
            continue
        file_parts = PurePosixPath(node.path).parts
        for index, model_path in enumerate(model_paths):
            base = PurePosixPath(model_path).parts
            if file_parts[: len(base)] != base:
                continue
            below = file_parts[len(base) :]
            # Decided by where the file is, not by the folder name: a team
            # folder can be called `root` (`models/root/`).
            if len(below) > 1:
                name, layer_path = below[0], f"{model_path}/{below[0]}"
            else:
                name, layer_path = _ROOT_LAYER, model_path
            placed.append(((index, below), (model_path, node, node.path, layer_path, name)))
            break
    return [entry for _, entry in sorted(placed, key=lambda item: item[0])]


def _model_kind(project_map: ProjectMap, node: Node) -> FolderKind:
    """The kind of one model, by the rules of `_folder_kinds`."""
    nodes = project_map.nodes

    def count(ids: tuple[str, ...], kind: str) -> int:
        return sum(1 for uid in ids if uid in nodes and nodes[uid].kind == kind)

    if _cleans_one(project_map, node):
        return "clean_up"
    if count(node.parents, "model") and count(node.children, "model"):
        return "middle"
    return "end"


def _domain_split(project_map: ProjectMap, placed: list[_Placed]) -> list[_Placed]:
    """Split a folder of one domain into the folders of its kinds (issue #75).

    Some teams keep a folder for each domain, with the kinds below it:
    `models/twitter_trending/staging/` and `models/twitter_trending/marts/`.
    The first folder below the model-path is then no kind: it holds clean-up
    models and end models. Such a folder holds no model of its own, and the
    folders below it differ in kind: the clean-up models are the most models
    in one of them and not in another. Its layers are then the folders one
    step lower. Each other folder stays as it is.
    """
    by_layer: dict[str, list[_Placed]] = defaultdict(list)
    for entry in placed:
        by_layer[entry[3]].append(entry)
    split: set[str] = set()
    for layer_path, entries in by_layer.items():
        if any(entry[0] == layer_path for entry in entries):
            continue  # a root layer
        if any(PurePosixPath(entry[2]).parent.as_posix() == layer_path for entry in entries):
            continue  # a model of its own
        below: dict[str, list[FolderKind]] = defaultdict(list)
        for _model_path, node, path, _layer, _name in entries:
            child = PurePosixPath(path).relative_to(layer_path).parts[0]
            below[child].append(_model_kind(project_map, node))
        clean = {child: 2 * kinds.count("clean_up") > len(kinds) for child, kinds in below.items()}
        if len(set(clean.values())) == 2:
            split.add(layer_path)
    result: list[_Placed] = []
    for model_path, node, path, layer_path, name in placed:
        if layer_path in split:
            child = PurePosixPath(path).relative_to(layer_path).parts[0]
            layer_path, name = f"{layer_path}/{child}", child
        result.append((model_path, node, path, layer_path, name))
    return result


def _build_layers(
    placed: list[tuple[str, Node, str, str, str]],
) -> tuple[list[LayerInfo], list[Detection]]:
    groups: dict[str, list[Node]] = defaultdict(list)
    names: dict[str, str] = {}
    at_root: set[str] = set()
    for model_path, node, _path, layer_path, name in placed:
        groups[layer_path].append(node)
        names[layer_path] = name
        if layer_path == model_path:
            at_root.add(layer_path)
    layers: list[LayerInfo] = []
    detections: list[Detection] = []
    for dir_path in sorted(groups):
        members = groups[dir_path]
        name = names[dir_path]
        root = dir_path in at_root
        prefix = prefix_detection([m.name for m in members], name, dir_path, root)
        detections.append(prefix)
        # One value that every model of the layer was configured with. Models
        # that no file configured, or that disagree, leave the layer undetermined.
        configured = {m.configured_materialized for m in members}
        unset = configured == {None}
        materialization = configured.pop() if len(configured) == 1 else None
        detections.append(materialization_detection(name, dir_path, materialization, root))
        layers.append(
            LayerInfo(
                name=name,
                path=dir_path,
                prefix=prefix.value if prefix.status == "detected" else None,
                materialization=materialization,
                unset=unset,
            )
        )
    return layers, detections


def _cleans_one(project_map: ProjectMap, node: Node) -> bool:
    """True when `node` reads one source, or one seed and no source, and no model."""
    nodes = project_map.nodes
    kinds = [nodes[uid].kind for uid in node.parents if uid in nodes]
    if "model" in kinds:
        return False
    sources = kinds.count("source")
    return sources == 1 or (sources == 0 and kinds.count("seed") == 1)


def _folder_kinds(
    project_map: ProjectMap,
    placed: list[tuple[str, Node, str, str, str]],
    layers: list[LayerInfo],
) -> tuple[tuple[tuple[str, FolderKind], ...], tuple[tuple[str, str], ...]]:
    """The kind of each layer, and the source of each clean-up model in a clean-up layer.

    The kind comes from what the models of the layer read in dbt's map, never
    from the name of the layer (spec 6.6.1, 14.2). A clean-up model reads
    exactly one source and no model. A middle model reads at least one model,
    and at least one model reads it. A layer is `clean_up` when more than half
    of its models are clean-up models, `middle` when more than half are middle
    models, and `end` in all other cases.

    A model that reads exactly one seed, no source and no model is a
    clean-up model too (issue #101): a team that loads its raw data with
    `dbt seed` cleans each seed in a `stg_` model. A model that reads one
    source and one seed is a clean-up model of the source. A snapshot is not
    an input.
    """
    nodes = project_map.nodes

    def of_kind(ids: tuple[str, ...], kind: str) -> list[Node]:
        return [nodes[uid] for uid in ids if uid in nodes and nodes[uid].kind == kind]

    members: dict[str, list[Node]] = defaultdict(list)
    for _model_path, node, _path, layer_path, _name in placed:
        members[layer_path].append(node)
    kinds: list[tuple[str, FolderKind]] = []
    sources: set[tuple[str, str]] = set()
    for layer in layers:
        models = members[layer.path]
        clean = [m for m in models if _cleans_one(project_map, m)]
        middle = [m for m in models if of_kind(m.parents, "model") and of_kind(m.children, "model")]
        kind: FolderKind
        if 2 * len(clean) > len(models):
            kind = "clean_up"
            for model in clean:
                found = of_kind(model.parents, "source")
                if not found:
                    continue  # the clean-up model of a seed
                (source,) = found
                if source.source_name is None or model.path is None:
                    raise ValueError(
                        f"dbt's map lists {source.unique_id} or {model.unique_id} without "
                        "a source name or a file path. This error is a dbtw bug."
                    )
                sources.add((PurePosixPath(model.path).parent.as_posix(), source.source_name))
        elif 2 * len(middle) > len(models):
            kind = "middle"
        else:
            kind = "end"
        kinds.append((layer.path, kind))
    return tuple(sorted(kinds)), tuple(sorted(sources))


def _model_info(project_map: ProjectMap, node: Node, path: str, layer_path: str) -> ModelInfo:
    parents = [project_map.nodes[uid] for uid in node.parents if uid in project_map.nodes]
    return ModelInfo(
        name=node.name,
        path=path,
        layer=layer_path,
        reads_sources=tuple(
            sorted(
                (p.source_name, p.name)
                for p in parents
                if p.kind == "source" and p.source_name is not None
            )
        ),
        reads_models=tuple(sorted(p.name for p in parents if p.kind == "model")),
        raw_code=node.raw_code,
        columns=tuple(column.name for column in node.columns),
        documented_in=node.documented_in or "",
    )


def _sources(project_map: ProjectMap, *, own: bool = True) -> tuple[SourceInfo, ...]:
    """The sources of the project, or with `own=False` the sources of its packages."""
    found: list[SourceInfo] = []
    for node in project_map.nodes.values():
        if node.kind != "source" or is_own(project_map, node) != own:
            continue
        if (
            node.source_name is None
            or node.declared_in is None
            or node.schema is None
            or node.identifier is None
        ):
            raise ValueError(
                f"dbt's map lists {node.unique_id} without a source name, a file, a schema "
                "or an identifier. This error is a dbtw bug."
            )
        found.append(
            SourceInfo(
                source_name=node.source_name,
                table=node.name,
                declared_in=node.declared_in,
                schema=node.schema,
                identifier=node.identifier,
                database=node.database,
            )
        )
    return tuple(sorted(found, key=lambda s: (s.declared_in, s.source_name, s.table)))


def _source_keys(project_map: ProjectMap) -> tuple[tuple[str, str, str], ...]:
    """(source name, table, column) for each source column that a `unique` test checks.

    Only dbt's own `unique` test counts (no namespace): it says that the
    column alone has one row for each value. A test of a package, or a test
    with no column, says nothing that the key card can propose.
    """
    found: set[tuple[str, str, str]] = set()
    for node in project_map.nodes.values():
        if node.kind != "source" or node.source_name is None or not is_own(project_map, node):
            continue
        for test in tests_on(project_map, node.unique_id):
            if test.test_name == "unique" and test.test_namespace is None and test.test_column:
                found.add((node.source_name, node.name, test.test_column))
    return tuple(sorted(found))


def _model_keys(project_map: ProjectMap) -> tuple[tuple[str, str], ...]:
    """(model name, column) for each column of a team model that a `unique` test checks.

    Only dbt's own `unique` test counts, as in `_source_keys`.
    """
    found: set[tuple[str, str]] = set()
    for node in project_map.nodes.values():
        if node.kind != "model" or not is_own(project_map, node):
            continue
        for test in tests_on(project_map, node.unique_id):
            if (
                test.test_name == "unique"
                and test.test_namespace is None
                and test.test_column
                and test.attached_to == node.unique_id
            ):
                found.add((node.name, test.test_column))
    return tuple(sorted(found))


def _vars_declared(raw: dict[str, Any], root: Path) -> tuple[tuple[str, Any], ...]:
    block = raw.get("vars")
    if block is None:
        return ()
    if not isinstance(block, dict):
        raise NotADbtProjectError(
            f"the dbt_project.yml at {root} has a 'vars' key that is not a mapping"
        )
    return tuple(sorted((str(k), v) for k, v in block.items()))
