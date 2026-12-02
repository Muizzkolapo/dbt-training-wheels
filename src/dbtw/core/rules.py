"""The rules that the team follows, found from the project map.

A rule shows only when the team follows it in at least `THRESHOLD` of the
places where it applies. Only models count (kind "model"), never seeds.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from dbtw.core.projectmap import Node, ProjectMap, tests_on

RuleKind = Literal["descriptions", "key_tests", "sources_declared", "folder_materialization"]

THRESHOLD = 0.8

_KIND_ORDER: tuple[RuleKind, ...] = (
    "descriptions",
    "key_tests",
    "sources_declared",
    "folder_materialization",
)
_KEY_PREFIXES = ("fct_", "dim_")
_COMBINATION_TEST = "dbt_utils_unique_combination_of_columns"


@dataclass(frozen=True, slots=True)
class Rule:
    kind: RuleKind
    folder: str | None
    followed: int
    applies_to: int
    teaches: str | None


def detect_rules(project_map: ProjectMap) -> tuple[Rule, ...]:
    """The rules that the team follows, in `RuleKind` order, then by folder (None first)."""
    candidates = [
        *_descriptions(project_map),
        *_key_tests(project_map),
        *_sources_declared(project_map),
        *_folder_materialization(project_map),
    ]
    shown = [r for r in candidates if r.applies_to > 0 and r.followed / r.applies_to >= THRESHOLD]
    return tuple(sorted(shown, key=lambda r: (_KIND_ORDER.index(r.kind), r.folder or "")))


def _models(project_map: ProjectMap) -> list[Node]:
    return [n for n in project_map.nodes.values() if n.kind == "model"]


def _descriptions(project_map: ProjectMap) -> Iterator[Rule]:
    models = _models(project_map)
    followed = sum(1 for m in models if m.description.strip())
    yield Rule("descriptions", None, followed, len(models), None)


def _has_key_tests(project_map: ProjectMap, model: Node) -> bool:
    """True when the model has a key test.

    The tool reads only the names of the tests. dbt names a generic test
    `<test>_<model>_<column>`. A model has a key test when it has
    `unique_<model>_<column>` and `not_null_<model>_<column>` for one column,
    or any test whose name starts with `dbt_utils_unique_combination_of_columns`.
    """
    names = [t.name for t in tests_on(project_map, model.unique_id)]
    if any(name.startswith(_COMBINATION_TEST) for name in names):
        return True
    unique = f"unique_{model.name}_"
    not_null = f"not_null_{model.name}_"
    unique_columns = {n[len(unique) :] for n in names if n.startswith(unique)}
    not_null_columns = {n[len(not_null) :] for n in names if n.startswith(not_null)}
    return bool(unique_columns & not_null_columns)


def _key_tests(project_map: ProjectMap) -> Iterator[Rule]:
    by_folder: dict[str, list[Node]] = {}
    for model in _models(project_map):
        if model.folder is not None and model.name.startswith(_KEY_PREFIXES):
            by_folder.setdefault(model.folder, []).append(model)
    for folder, models in by_folder.items():
        followed = sum(1 for m in models if _has_key_tests(project_map, m))
        yield Rule("key_tests", folder, followed, len(models), "dbt test")


def _sources_declared(project_map: ProjectMap) -> Iterator[Rule]:
    nodes = project_map.nodes
    sources = [n for n in nodes.values() if n.kind == "source"]
    followed = sum(
        1 for s in sources if any(c in nodes and nodes[c].kind == "model" for c in s.children)
    )
    yield Rule("sources_declared", None, followed, len(sources), "source()")


def _folder_materialization(project_map: ProjectMap) -> Iterator[Rule]:
    for folder in project_map.folders:
        models = [
            n
            for uid in folder.models
            if (n := project_map.nodes.get(uid)) is not None and n.kind == "model"
        ]
        if len(models) >= 2 and len({m.materialized for m in models}) == 1:
            yield Rule(
                "folder_materialization", folder.path, len(models), len(models), "materialized"
            )
