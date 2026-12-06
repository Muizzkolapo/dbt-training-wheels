"""The rules that the team follows, found from the project map.

A rule shows only when the team follows it in at least `THRESHOLD` of the
places where it applies. Only models count (kind "model"), never seeds.
"""

from __future__ import annotations

from collections import Counter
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
KEY_PREFIXES = ("fct_", "dim_")
_COMBINATION_NAMESPACE = "dbt_utils"
_COMBINATION_TEST = "unique_combination_of_columns"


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


# The tour shows at most this many rules of one kind that are about a folder
# (issue #76: spellbook gave 71 pages that differ only by folder).
TOUR_RULES_PER_KIND = 5


def tour_rules(project_map: ProjectMap) -> tuple[Rule, ...]:
    """The rules of the tour: `detect_rules`, with at most `TOUR_RULES_PER_KIND`
    rules about a folder for each kind.

    The folders with the most models stay: they show the rule best. The order
    stays the order of `detect_rules`.
    """
    rules = detect_rules(project_map)
    kept: set[Rule] = set()
    for kind in _KIND_ORDER:
        of_kind = [r for r in rules if r.kind == kind and r.folder is not None]
        of_kind.sort(key=lambda r: (-r.applies_to, r.folder or ""))
        kept.update(of_kind[:TOUR_RULES_PER_KIND])
    return tuple(r for r in rules if r.folder is None or r in kept)


def _models(project_map: ProjectMap) -> list[Node]:
    """The models of the project. A model of a dbt package follows the rules of
    its package, not of the team (issue #77)."""
    own = project_map.project_name
    return [
        n
        for n in project_map.nodes.values()
        if n.kind == "model" and n.unique_id.split(".")[1] == own
    ]


def _descriptions(project_map: ProjectMap) -> Iterator[Rule]:
    models = _models(project_map)
    followed = sum(1 for m in models if m.description.strip())
    yield Rule("descriptions", None, followed, len(models), None)


def _has_key_tests(project_map: ProjectMap, model: Node) -> bool:
    """True when the model has a key test.

    The tool reads what each test checks from the manifest, not the test name.
    dbt shortens a long test name, so a name does not always show the test.
    A model has a key test when it has `unique` and `not_null` on one column,
    or the `dbt_utils` test `unique_combination_of_columns`.
    """
    tests = [t for t in tests_on(project_map, model.unique_id) if t.attached_to == model.unique_id]
    if any(
        t.test_namespace == _COMBINATION_NAMESPACE and t.test_name == _COMBINATION_TEST
        for t in tests
    ):
        return True
    unique = {t.test_column for t in tests if t.test_name == "unique" and t.test_column}
    not_null = {t.test_column for t in tests if t.test_name == "not_null" and t.test_column}
    return bool(unique & not_null)


def _key_tests(project_map: ProjectMap) -> Iterator[Rule]:
    by_folder: dict[str, list[Node]] = {}
    for model in _models(project_map):
        if model.folder is not None and model.name.startswith(KEY_PREFIXES):
            by_folder.setdefault(model.folder, []).append(model)
    for folder, models in by_folder.items():
        followed = sum(1 for m in models if _has_key_tests(project_map, m))
        yield Rule("key_tests", folder, followed, len(models), "data test")


def _sources_declared(project_map: ProjectMap) -> Iterator[Rule]:
    nodes = project_map.nodes
    own = project_map.project_name
    sources = [n for n in nodes.values() if n.kind == "source" and n.unique_id.split(".")[1] == own]
    followed = sum(
        1 for s in sources if any(c in nodes and nodes[c].kind == "model" for c in s.children)
    )
    yield Rule("sources_declared", None, followed, len(sources), "source()")


def common_materialization(project_map: ProjectMap, folder: str) -> tuple[str | None, int, int]:
    """The materialization that most models in `folder` have, how many have it, and the count.

    Seeds are not models and do not count. With a tie, the first model by id wins.
    """
    found = next((f for f in project_map.folders if f.path == folder), None)
    models = [
        n
        for uid in (found.models if found else ())
        if (n := project_map.nodes.get(uid)) is not None and n.kind == "model"
    ]
    if not models:
        return None, 0, 0
    value, followed = Counter(m.materialized for m in models).most_common(1)[0]
    return value, followed, len(models)


def _folder_materialization(project_map: ProjectMap) -> Iterator[Rule]:
    for folder in project_map.folders:
        _value, followed, models = common_materialization(project_map, folder.path)
        if models >= 2:
            yield Rule("folder_materialization", folder.path, followed, models, "materialized")
