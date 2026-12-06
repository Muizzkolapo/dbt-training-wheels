"""What the tour pages show: folders, models, the chain to a dashboard, a rule.

Each value is project data from the project map.
"""

from __future__ import annotations

from dbtw.core.context.from_map import folder_kinds
from dbtw.core.context.types import FolderKind
from dbtw.core.prefix import USUAL_MEANINGS, several_prefixes
from dbtw.core.projectmap import Node, ProjectMap, chain_to_exposure
from dbtw.core.rules import Rule, common_materialization


def _of_kind(project_map: ProjectMap, kind: FolderKind) -> tuple[list[str], list[Node]]:
    """The paths of the team's folders of `kind`, and the models in them, in path order.

    A folder of the map can lie below a team folder (`models/staging/shop`
    below `models/staging`). It belongs to the team folder with the longest
    path that holds it.
    """
    kinds = folder_kinds(project_map)
    paths = sorted(path for path, found in kinds.items() if found == kind)
    models: list[Node] = []
    for path in paths:
        for folder in project_map.folders:
            owner = max(
                (p for p in kinds if folder.path == p or folder.path.startswith(f"{p}/")),
                key=len,
                default=None,
            )
            if owner != path:
                continue
            models.extend(
                node for uid in folder.models if (node := project_map.nodes[uid]).kind == "model"
            )
    return paths, models


def _several_prefixes(project_map: ProjectMap) -> dict[str, list[str]]:
    """The prefixes of each folder whose models do not all start with the same prefix.

    `Folder.prefix_status` is "none" both for a folder whose models share no
    prefix and for one whose models have none. A marts folder of `fct_` and
    `dim_` models is the first kind, and the page names its prefixes
    (`several_prefixes`).
    """
    found: dict[str, list[str]] = {}
    for folder in project_map.folders:
        names = [
            node.name for uid in folder.models if (node := project_map.nodes[uid]).kind == "model"
        ]
        if prefixes := several_prefixes(names):
            found[folder.path] = list(prefixes)
    return found


def tour_data(
    key: str, project_map: ProjectMap, rule: Rule | None
) -> tuple[dict[str, object], list[str]]:
    """What the page `key` shows, and the tree lines (ids or folders) it is about."""
    nodes = project_map.nodes
    if key == "folders":
        several = _several_prefixes(project_map)
        shown = sorted({prefix for prefixes in several.values() for prefix in prefixes})
        return {
            "folders": project_map.folders,
            "several_prefixes": several,
            # The usual meaning of each prefix that the page names and that
            # has one (persona round 4, U5).
            "usual": [(p, USUAL_MEANINGS[p]) for p in shown if p in USUAL_MEANINGS],
        }, []
    if key in ("staging", "mart"):
        paths, models = _of_kind(project_map, "clean_up" if key == "staging" else "end")
        return {"models": models, "folder_paths": paths}, [m.unique_id for m in models]
    if key == "materialized":
        folders = [
            f for f in project_map.folders if any(nodes[u].kind == "model" for u in f.models)
        ]
        return {"folders": folders}, [f.path for f in folders]
    if key == "data_moves":
        chain = chain_to_exposure(project_map)
        source = chain[0] if chain and chain[0].kind == "source" else None
        # A source id is source.<project>.<source name>.<table name>.
        parts = source.unique_id.split(".") if source else ["", "", "", ""]
        data = {
            "chain": chain,
            "first": chain[1] if source and len(chain) > 1 else None,
            "source_name": parts[2],
            "table_name": parts[3],
            "seed": _seed_of(project_map, source),
        }
        return data, [n.unique_id for n in chain]
    if key == "ref":
        readers = [
            n
            for n in sorted(nodes.values(), key=lambda n: n.name)
            if n.kind == "model" and any(nodes[p].kind == "model" for p in n.parents if p in nodes)
        ]
        on_chain = [n for n in chain_to_exposure(project_map) if n in readers]
        model = on_chain[-1] if on_chain else (readers[0] if readers else None)
        parents = [nodes[p] for p in model.parents if nodes[p].kind == "model"] if model else []
        shown = [model, *parents] if model else []
        return {"model": model, "parents": parents}, [n.unique_id for n in shown]
    assert rule is not None
    if rule.folder is None:
        return {"made_as": None}, []
    made_as, _followed, _models = common_materialization(project_map, rule.folder)
    return {"made_as": made_as}, [rule.folder]


def _seed_of(project_map: ProjectMap, source: Node | None) -> str | None:
    """The seed that loads the raw table of `source`, or None.

    Some teams load raw data with `dbt seed` and declare a source on each seed
    table (jaffle-sl-template). Then dbt loads the raw table, not another
    tool (issue #102). A source is on a seed when its table name in the
    warehouse is the name of a seed of the project.
    """
    if source is None or source.identifier is None:
        return None
    wanted = source.identifier.casefold()
    for node in project_map.nodes.values():
        if node.kind == "seed" and node.name.casefold() == wanted:
            return node.name
    return None
