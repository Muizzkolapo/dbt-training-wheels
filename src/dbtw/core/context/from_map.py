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

    return ProjectContext(
        root=project_map.root,
        project_name=project_map.project_name,
        model_paths=model_paths,
        layers=tuple(layers),
        existing_models=tuple(
            ModelInfo(name=node.name, path=path, layer=layer) for _, node, path, layer in placed
        ),
        existing_sources=_sources(project_map),
        vars_declared=_vars_declared(raw, project_file.parent),
        detections=tuple(detections),
    )


def _own(project_map: ProjectMap, node: Node) -> bool:
    """True for a node of this project; the manifest also lists package nodes."""
    return node.unique_id.split(".")[1] == project_map.project_name


def _placed_models(
    project_map: ProjectMap, model_paths: tuple[str, ...]
) -> list[tuple[str, Node, str, str]]:
    """Each model as (model path, node, file path, layer name), in file-path order."""
    placed: list[tuple[tuple[int, tuple[str, ...]], tuple[str, Node, str, str]]] = []
    for node in project_map.nodes.values():
        if node.kind != "model" or node.path is None or not _own(project_map, node):
            continue
        file_parts = PurePosixPath(node.path).parts
        for index, model_path in enumerate(model_paths):
            base = PurePosixPath(model_path).parts
            if file_parts[: len(base)] != base:
                continue
            below = file_parts[len(base) :]
            layer = below[0] if len(below) > 1 else _ROOT_LAYER
            placed.append(((index, below), (model_path, node, node.path, layer)))
            break
    return [entry for _, entry in sorted(placed, key=lambda item: item[0])]


def _build_layers(
    placed: list[tuple[str, Node, str, str]],
) -> tuple[list[LayerInfo], list[Detection]]:
    groups: dict[str, list[Node]] = defaultdict(list)
    bases: dict[str, str] = {}
    for model_path, node, _path, layer in placed:
        groups[layer].append(node)
        bases.setdefault(layer, model_path)
    layers: list[LayerInfo] = []
    detections: list[Detection] = []
    for name in sorted(groups):
        members = groups[name]
        dir_path = bases[name] if name == _ROOT_LAYER else f"{bases[name]}/{name}"
        prefix = prefix_detection([m.name for m in members], name, dir_path)
        detections.append(prefix)
        # One value that every model of the layer was configured with. Models
        # that no file configured, or that disagree, leave the layer undetermined.
        configured = {m.configured_materialized for m in members}
        materialization = configured.pop() if len(configured) == 1 else None
        detections.append(materialization_detection(name, dir_path, materialization))
        layers.append(
            LayerInfo(
                name=name,
                path=dir_path,
                prefix=prefix.value if prefix.status == "detected" else None,
                materialization=materialization,
            )
        )
    return layers, detections


def _sources(project_map: ProjectMap) -> tuple[SourceInfo, ...]:
    found = [
        SourceInfo(source_name=node.source_name, table=node.name, declared_in=node.declared_in)
        for node in project_map.nodes.values()
        if node.kind == "source"
        and _own(project_map, node)
        and node.source_name is not None
        and node.declared_in is not None
    ]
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
