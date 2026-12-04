"""Builds a ProjectContext from dbt's project map.

The map comes from the manifest that `dbt parse` wrote. The manifest holds the
models, the sources and the materialization that the project set. One fact is
not in the manifest: the `vars:` of dbt_project.yml. This module reads that
file for the vars, and for whether `model-paths` is set.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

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
)
from dbtw.core.projectmap import Node, ProjectMap

_ROOT_LAYER = "root"


def context_from_map(project_map: ProjectMap) -> ProjectContext:
    """The context of the project that `project_map` describes."""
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

    placed = _placed_models(project_map, model_paths)
    layers, layer_detections = _build_layers(placed)
    detections.extend(layer_detections)
    folder_kinds, clean_up_sources = _folder_kinds(project_map, placed, layers)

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
    )


def folder_kinds(project_map: ProjectMap) -> dict[str, FolderKind]:
    """The kind of each team folder of `project_map`, by folder path.

    This is the one rule for the kind of a folder. `context_from_map` and the
    guide tour both use it.
    """
    placed = _placed_models(project_map, project_map.paths.models)
    layers, _detections = _build_layers(placed)
    kinds, _sources = _folder_kinds(project_map, placed, layers)
    return dict(kinds)


def is_own(project_map: ProjectMap, node: Node) -> bool:
    """True for a node of this project; the manifest also lists package nodes."""
    return node.unique_id.split(".")[1] == project_map.project_name


def _placed_models(
    project_map: ProjectMap, model_paths: tuple[str, ...]
) -> list[tuple[str, Node, str, str, str]]:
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
        materialization = configured.pop() if len(configured) == 1 else None
        detections.append(materialization_detection(name, dir_path, materialization, root))
        layers.append(
            LayerInfo(
                name=name,
                path=dir_path,
                prefix=prefix.value if prefix.status == "detected" else None,
                materialization=materialization,
            )
        )
    return layers, detections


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

    Only sources and models count as inputs. A seed or a snapshot that a
    model reads is neither: a model that reads one source and one seed is a
    clean-up model, and a model that reads only seeds is not.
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
        clean = [
            m
            for m in models
            if len(of_kind(m.parents, "source")) == 1 and not of_kind(m.parents, "model")
        ]
        middle = [m for m in models if of_kind(m.parents, "model") and of_kind(m.children, "model")]
        kind: FolderKind
        if 2 * len(clean) > len(models):
            kind = "clean_up"
            for model in clean:
                (source,) = of_kind(model.parents, "source")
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
    )


def _sources(project_map: ProjectMap) -> tuple[SourceInfo, ...]:
    found: list[SourceInfo] = []
    for node in project_map.nodes.values():
        if node.kind != "source" or not is_own(project_map, node):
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
            )
        )
    return tuple(sorted(found, key=lambda s: (s.declared_in, s.source_name, s.table)))


def _vars_declared(raw: dict[str, Any], root: Path) -> tuple[tuple[str, Any], ...]:
    block = raw.get("vars")
    if block is None:
        return ()
    if not isinstance(block, dict):
        raise NotADbtProjectError(
            f"the dbt_project.yml at {root} has a 'vars' key that is not a mapping"
        )
    return tuple(sorted((str(k), v) for k, v in block.items()))
