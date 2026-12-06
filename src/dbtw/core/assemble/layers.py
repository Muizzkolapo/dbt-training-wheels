"""Places each new model in one of the team's own folders.

The folders and their kinds come from dbt's map (`ProjectContext.folder_kinds`).
The kind of a folder comes from what its models read, never from its name
(spec 6.6, 14.2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from dbtw.core.context import FolderKind, LayerInfo, ModelInfo, ProjectContext
from dbtw.core.passes import Option


def team_folders(ctx: ProjectContext) -> dict[FolderKind, tuple[LayerInfo, ...]]:
    """The layers of the project by kind, each tuple sorted by path."""
    kinds = dict(ctx.folder_kinds)
    folders: dict[FolderKind, list[LayerInfo]] = {"clean_up": [], "middle": [], "end": []}
    for layer in sorted(ctx.layers, key=lambda la: la.path):
        kind = kinds.get(layer.path)
        if kind is None:
            raise ValueError(
                f"the project context has no kind for the layer {layer.path}. "
                "`context_from_map` gives a kind to every layer. This error is a dbtw bug."
            )
        folders[kind].append(layer)
    return {kind: tuple(found) for kind, found in folders.items()}


# Which rule placed a model, as `placement_for` reads the dependency graph.
# Each rule gives the kind of folder (`FolderKind`) that the model belongs in.
#
# `one_table`: the model reads no model of ours and at most one table from
# outside this conversion. That is what a clean-up model is: it tidies one raw
# table, one for one, and joins nothing -- the definition the glossary gives
# the reader for a staging model. Kind `clean_up`. Not a guess.
#
# `read_by_models`: the model reads our models and other models of ours read
# it. Something demonstrably reads it, so it is a middle model. Not a guess.
#
# `end_of_chain`: the model reads our models and nothing reads it. That looks
# like the end of the pipeline, and it is equally what a middle model looks
# like on the day before the end model that will read it is written. A guess.
#
# `joins_read` and `joins_unread`: the model reads no model of ours, but it
# reads tables from outside this conversion two or more times. A join of two
# tables, a UNION of two, an `IN (SELECT ...)` against a second table and a
# self-join of one table all qualify: each combines rows from two reads. So it
# is not a one-for-one clean-up model, whatever else the graph says about its
# inputs. Reads are counted, not only distinct tables, because a self-join
# reads one table and still joins -- and the glossary says that a staging
# model uses no joins. The proposal is the kind after clean-up that the graph
# supports: middle when other models read it, end when nothing does. Both are
# guesses, because nothing in the SQL says whether the combined table is a
# step or a product.
#
# `reads_project_models`: the model reads no model of this conversion and at
# most one outside table, but that table is a model that the project already
# has (`stg_orders`). A model that reads a model is not a clean-up model
# (spec 6.6.1). Nothing of this conversion reads it, so it looks like an end
# model, and that is a guess for the same reason as `end_of_chain`. When a
# model of this conversion reads it, the rule is `read_by_models`.
#
# `groups_read` and `groups_unread`: the model reads one table one time, but it
# groups the rows (GROUP BY, an aggregate such as SUM or COUNT, or DISTINCT).
# A clean-up model keeps one row for each row of its raw table, so this model
# is not a clean-up model (issue #101: convert put an aggregate into staging
# with the stg_ prefix). The proposal is the same as for `joins_*`.
#
# Asking about every model instead was the first shape of the question and was
# wrong twice over: it put a screen in front of placements nothing was unsure
# of, and on a ten-model script it added ten screens to a walk whose whole
# claim is that it asks what matters.
Rule = Literal[
    "one_table",
    "read_by_models",
    "end_of_chain",
    "joins_read",
    "joins_unread",
    "reads_project_models",
    "groups_read",
    "groups_unread",
]

_GUESSED: frozenset[Rule] = frozenset(
    {
        "end_of_chain",
        "joins_read",
        "joins_unread",
        "reads_project_models",
        "groups_read",
        "groups_unread",
    }
)


@dataclass(frozen=True, slots=True)
class Placement:
    """The kind of folder the dependency graph proposes for one model, and
    the rule that proposed it.

    `tables` is how many distinct tables the model reads that this
    conversion does not build, not counting its own target. `reads` is how
    many times the body reads such a table: a self-join is one table and two
    reads. The rule decides on `reads`, and the reason names both, so they
    are carried rather than counted twice.
    """

    kind: FolderKind
    rule: Rule
    tables: int
    reads: int

    @property
    def asked(self) -> bool:
        """Whether this placement is a guess that the reader is asked about."""
        return self.rule in _GUESSED


def placement_for(
    name: str,
    deps: Mapping[str, frozenset[str]],
    dependents: Mapping[str, frozenset[str]],
    tables: int,
    reads: int,
    *,
    reads_models: bool = False,
    groups: bool = False,
) -> Placement:
    """`reads_models` is True when the model reads a model that the project
    already has. Such a read counts in `tables` and `reads`, because no model
    of this conversion builds it, but it is a model, so the model is never a
    clean-up model. `groups` is True when the model groups rows: it is never a
    clean-up model either."""
    read_by_ours = bool(dependents.get(name))
    if not deps.get(name):
        if reads < 2 and reads_models:
            if read_by_ours:
                return Placement("middle", "read_by_models", tables, reads)
            return Placement("end", "reads_project_models", tables, reads)
        if reads < 2 and groups:
            if read_by_ours:
                return Placement("middle", "groups_read", tables, reads)
            return Placement("end", "groups_unread", tables, reads)
        if reads < 2:
            return Placement("clean_up", "one_table", tables, reads)
        if read_by_ours:
            return Placement("middle", "joins_read", tables, reads)
        return Placement("end", "joins_unread", tables, reads)
    if read_by_ours:
        return Placement("middle", "read_by_models", tables, reads)
    return Placement("end", "end_of_chain", tables, reads)


@dataclass(frozen=True, slots=True)
class Target:
    """The folder that a new model goes in, and why.

    `layer` is the team folder whose name prefix and materialization the
    model takes. It is None when the team has no folder for the model: the
    model then goes to the model-path root. `folder` is the folder that holds
    the file. It is the layer path, a sub-folder of the layer (one sub-folder
    for each source), or the model-path root.

    `reason` and `plain` are empty when the model goes to the one folder of
    its own kind and there is nothing to say. In every other case they say
    which folder and why, so no choice is silent. `differs` is True when the
    team differs from common dbt practice (spec 6.6.6): the record of the
    placement is then a tier-2 caution that the reader sees.
    """

    layer: LayerInfo | None
    folder: str
    reason: str = ""
    plain: str = ""
    differs: bool = False


# How the reason texts name the models of each kind.
_KIND_WORDS: Mapping[FolderKind, str] = {
    "clean_up": "models that clean up one raw table",
    "middle": "middle models, which read models and which models read",
    "end": "end models, which no model reads",
}


def target_for(
    name: str,
    placement: Placement,
    ctx: ProjectContext,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
    source: str | None,
    reader: Reader | None,
    near: tuple[str, ...] = (),
) -> Target:
    """The folder for the new model `name` that `placement` placed.

    `source` is the source name of the one raw table that a clean-up model
    reads, or None when the table has no schema. `reader` is the end model
    that reads `name` (`Reader`), for a middle model when the team has no
    middle folder (spec 14.2).

    The order, for each kind:

    - clean-up: the clean-up folder of the same source; else a new sub-folder
      named after the source, when the team keeps one sub-folder for each
      source; else the clean-up folder; else, with a caution (spec 6.6.6), the
      end folder, the middle folder or the model-path root.
    - middle: the middle folder; else the folder of the end model that reads
      it; else the end folder; else the model-path root.
    - end: the end folder; else the middle folder; else the model-path root.

    When the team has more than one folder of the kind, the folder nearest to
    what the model reads (`near`, `_nearest`), else the first folder by path.
    The reason says which. A placement with no middle folder or no clean-up folder differs
    from common dbt practice (spec 6.6.6), so its record is a caution.
    """
    if placement.kind == "clean_up":
        return _clean_up_target(name, ctx, folders, source)
    if placement.kind == "middle":
        return _middle_target(name, ctx, folders, reader, near)
    return _end_target(name, ctx, folders, near)


def _clean_up_target(
    name: str,
    ctx: ProjectContext,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
    source: str | None,
) -> Target:
    clean_ups = folders["clean_up"]
    if not clean_ups:
        return _without_clean_up_folder(name, ctx, folders)
    same = sorted(folder for folder, read in ctx.clean_up_sources if read == source)
    if same:
        folder = same[0]
        layer = _layer_holding(folder, clean_ups, ctx.model_paths)
        if folder == layer.path and len(clean_ups) == 1:
            return Target(layer, folder)
        reason = (
            f"{name} reads a raw table of the source {source}. The team keeps the clean-up "
            f"models of {source} in {folder}/. So the tool puts {name} in that folder"
        )
        plain = (
            f"{name} reads a raw table of {source}. Your project keeps the models that clean "
            f"up the tables of {source} in {folder}/. So this tool put {name} there."
        )
        return Target(layer, folder, reason, plain)
    layer = clean_ups[0]
    if _one_sub_folder_per_source(ctx, clean_ups):
        if source is None:
            reason = (
                "The team keeps the clean-up models of each source in a sub-folder named "
                f"after the source. The raw table that {name} reads has no schema, so no "
                f"source name is known. So the tool puts {name} in {layer.path}/"
            )
            plain = (
                "Your project keeps the models of each source in a folder named after the "
                f"source. The table that {name} reads has no schema name. So this tool put "
                f"{name} in {layer.path}/."
            )
            return Target(layer, layer.path, reason, plain)
        folder = f"{layer.path}/{source}"
        reason = (
            "The team keeps the clean-up models of each source in a sub-folder named after "
            f"the source. No folder holds clean-up models of the source {source}. So the "
            f"tool puts {name} in the new folder {folder}/, beside the other source "
            "folders"
        )
        plain = (
            "Your project keeps the models of each source in a folder named after the "
            f"source. No folder holds models of {source} yet. So this tool put {name} in a "
            f"new folder, {folder}/."
        )
        return Target(layer, folder, reason, plain)
    of_source = f"the source {source}" if source is not None else "this raw table"
    if len(clean_ups) == 1:
        held = {
            folder
            for folder, _ in ctx.clean_up_sources
            if layer_holds(layer, folder, ctx.model_paths)
        }
        if layer.path in held:
            return Target(layer, layer.path)
        # Every clean-up model of the team sits in a sub-folder, and the
        # sub-folders are not named after their sources. The model goes to
        # the layer folder itself, and the reason says so.
        reason = (
            f"The team keeps its clean-up models in sub-folders of {layer.path}/, and no "
            f"sub-folder holds clean-up models of {of_source}. So the tool puts "
            f"{name} in {layer.path}/"
        )
        plain = (
            f"Your project keeps its models that clean up a raw table in sub-folders of "
            f"{layer.path}/. No sub-folder is for {of_source}. So this tool put {name} in "
            f"{layer.path}/."
        )
        return Target(layer, layer.path, reason, plain)
    reason = (
        "The team keeps clean-up models in more than one folder, and no folder holds "
        f"clean-up models of {of_source}. So the tool puts {name} in "
        f"{layer.path}/, the first folder by path"
    )
    plain = (
        "Your project has more than one folder for models that clean up a raw table. "
        f"So this tool put {name} in the first folder by path, {layer.path}/."
    )
    return Target(layer, layer.path, reason, plain)


def clean_up_name(
    table: str,
    source: str | None,
    target: Target,
    ctx: ProjectContext,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
) -> str:
    """The name of a new clean-up model of the raw table `table` of `source`.

    The team's own naming, from its clean-up models (spec 6.6.4, persona
    round after S4, finding 12). A clean-up model here is a model in a
    clean-up folder that reads one source table and no model. The rules, in
    order:

    1. The clean-up models of the same source all name the table after one
       stem: the stem, then the table (`stg_shop__orders` and
       `stg_shop__customers` give `stg_shop__order_items`).
    2. Else all clean-up models of the team name the source and the table
       with one prefix and one separator: the prefix, the source, the
       separator, then the table (`stg_shop__orders` gives
       `stg_billing__invoices` for the source `billing`).
    3. Else the name prefix of the target folder, then the table.
    """
    clean_up = {layer.path for layer in folders["clean_up"]}
    models = [
        model
        for model in ctx.existing_models
        if model.layer in clean_up and len(model.reads_sources) == 1 and not model.reads_models
    ]
    same = [model for model in models if model.reads_sources[0][0] == source]
    stems = {_stem(model) for model in same}
    if same and len(stems) == 1:
        (stem,) = stems
        if stem is not None:
            return f"{stem}{table}"
    shapes = {_shape(model) for model in models}
    if source is not None and models and len(shapes) == 1:
        (shape,) = shapes
        if shape is not None:
            prefix, separator = shape
            return f"{prefix}{source}{separator}{table}"
    prefix = target.layer.prefix if target.layer is not None and target.layer.prefix else ""
    return f"{prefix}{table}"


def _stem(model: ModelInfo) -> str | None:
    """The part of the name of `model` before the name of the table it cleans, or None.

    None when the name does not end with the table name.
    """
    table = model.reads_sources[0][1]
    if not model.name.casefold().endswith(table.casefold()):
        return None
    return model.name[: len(model.name) - len(table)]


def _shape(model: ModelInfo) -> tuple[str, str] | None:
    """(prefix, separator) when the stem of `model` is prefix + source + separator.

    The separator is not empty and has no letter or digit (`__`), so that the
    source name ends where the separator starts. None in all other cases.
    """
    stem = _stem(model)
    source = model.reads_sources[0][0]
    if stem is None:
        return None
    at = stem.casefold().rfind(source.casefold())
    if at < 0:
        return None
    separator = stem[at + len(source) :]
    if not separator or any(char.isalnum() for char in separator):
        return None
    return stem[:at], separator


def layer_holds(layer: LayerInfo, folder: str, model_paths: Sequence[str]) -> bool:
    """True when `folder` is the layer folder or a sub-folder of it.

    A layer at a model-path root (its path is in `model_paths`) holds only
    its own folder: each folder below a model-path root is a layer of its
    own. The layer name does not decide this, because a team folder can be
    called `root` (`models/root/`).
    """
    if folder == layer.path:
        return True
    return layer.path not in model_paths and folder.startswith(f"{layer.path}/")


def _layer_holding(
    folder: str, layers: tuple[LayerInfo, ...], model_paths: Sequence[str]
) -> LayerInfo:
    """The layer that is `folder` or that holds `folder` as a sub-folder."""
    for layer in layers:
        if layer_holds(layer, folder, model_paths):
            return layer
    raise ValueError(
        f"no clean-up layer holds the folder {folder}. `context_from_map` records only "
        "folders of clean-up layers. This error is a dbtw bug."
    )


def _one_sub_folder_per_source(ctx: ProjectContext, clean_ups: tuple[LayerInfo, ...]) -> bool:
    """True when the team keeps one sub-folder for each source.

    Each clean-up model sits in a sub-folder of its layer, the clean-up
    models of each sub-folder read one source only, and each sub-folder is
    named after that source (`staging/shop/` for the source `shop`). Without
    the last check, a team that keeps all clean-up models in `staging/core/`
    would be said to name its sub-folders after sources, which is false.
    """
    if not ctx.clean_up_sources:
        return False
    read_in: dict[str, set[str]] = {}
    for folder, source in ctx.clean_up_sources:
        read_in.setdefault(folder, set()).add(source)
    paths = {layer.path for layer in clean_ups}
    return all(
        folder not in paths and sources == {PurePosixPath(folder).name}
        for folder, sources in read_in.items()
    )


def _without_clean_up_folder(
    name: str, ctx: ProjectContext, folders: Mapping[FolderKind, tuple[LayerInfo, ...]]
) -> Target:
    """Spec 6.6.6 and 14.2: the team follows another practice, and the tool says so."""
    lead = (
        "The team has no folder for models that clean up one raw table. Common dbt "
        "practice keeps those models in a folder of their own"
    )
    plain_lead = (
        "Your project has no folder for models that clean up one raw table. Most dbt "
        "projects keep those models in a folder of their own."
    )
    for kind in ("end", "middle"):
        found = folders[kind]
        if found:
            layer = found[0]
            reason = (
                f"{lead}. The tool follows the team and puts {name} in "
                f"{layer.path}/, with the {_KIND_WORDS[kind]}"
            )
            plain = f"{plain_lead} This tool follows your project and put {name} in {layer.path}/."
            return Target(layer, layer.path, reason, plain, differs=True)
    root = _root(ctx)
    reason = (
        f"{lead}. The team also has no folder for end models or middle models. So the "
        f"tool puts {name} at the model-path root, {root}/"
    )
    plain = f"{plain_lead} This tool follows your project and put {name} in {root}/."
    return Target(None, root, reason, plain, differs=True)


# The end model that reads a middle model: its folder, its name, and the
# middle models between the two, in reading order (empty when it reads the
# middle model directly). See `target_for`.
Reader = tuple[LayerInfo, str, tuple[str, ...]]


def _middle_target(
    name: str,
    ctx: ProjectContext,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
    reader: Reader | None,
    near: tuple[str, ...] = (),
) -> Target:
    """Spec 14.2 and 6.6.6: with no middle folder, the team differs from
    common dbt practice. The model goes to the folder of its end model, and
    the record is a caution."""
    middles = folders["middle"]
    if middles:
        return _first_of_kind(name, "middle", middles, near)
    lead = (
        f"The team has no folder for {_KIND_WORDS['middle']}. Common dbt practice keeps "
        "those models in a folder of their own"
    )
    plain_lead = (
        "Your project has no folder for models in the middle of the chain. Most dbt "
        "projects keep those models in a folder of their own."
    )
    if reader is not None:
        layer, end_model, via = reader
        through = f" through {_listed(via)}" if via else ""
        reason = (
            f"{lead}. {end_model} reads {name}{through}. So the tool follows the "
            f"team and puts {name} in {layer.path}/, the folder of {end_model}"
        )
        plain = (
            f"{plain_lead} This tool follows your project and put {name} in {layer.path}/, "
            f"beside {end_model}."
        )
        return Target(layer, layer.path, reason, plain, differs=True)
    ends = folders["end"]
    if ends:
        layer = ends[0]
        reason = (
            f"{lead}. So the tool follows the team and puts {name} in {layer.path}/, "
            "with the end models"
        )
        plain = f"{plain_lead} This tool follows your project and put {name} in {layer.path}/."
        return Target(layer, layer.path, reason, plain, differs=True)
    root = _root(ctx)
    reason = (
        f"{lead}. The team also has no folder for end models. So the tool puts "
        f"{name} at the model-path root, {root}/"
    )
    plain = f"{plain_lead} This tool follows your project and put {name} in {root}/."
    return Target(None, root, reason, plain, differs=True)


def _listed(items: tuple[str, ...]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _end_target(
    name: str,
    ctx: ProjectContext,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
    near: tuple[str, ...] = (),
) -> Target:
    ends = folders["end"]
    if ends:
        return _first_of_kind(name, "end", ends, near)
    middles = folders["middle"]
    lead = f"The team has no folder for {_KIND_WORDS['end']}"
    plain_lead = "Your project has no folder for models at the end of the chain."
    if middles:
        layer = middles[0]
        reason = f"{lead}. So the tool puts {name} in {layer.path}/, with the middle models"
        plain = f"{plain_lead} So this tool put {name} in {layer.path}/."
        return Target(layer, layer.path, reason, plain)
    root = _root(ctx)
    reason = (
        f"{lead}, and no folder for middle models. So the tool puts {name} at the "
        f"model-path root, {root}/"
    )
    plain = f"{plain_lead} So this tool put {name} in {root}/."
    return Target(None, root, reason, plain)


def _nearest(found: tuple[LayerInfo, ...], near: tuple[str, ...]) -> LayerInfo | None:
    """The one folder of `found` nearest to what a new model reads, or None (issue #75).

    `near` holds the folders of the team models that the new model reads,
    and the source names of the raw tables that it reads. A folder scores
    one point for each of them that is in its path as a folder name:
    `models/intermediate/procurement` is near `models/staging/procurement`
    and near the source `procurement`. None when no folder scores, or when
    two folders have the top score: the tool cannot choose then.
    """
    words = [PurePosixPath(item).name.casefold() for item in near if item]
    if not words:
        return None
    scores = {
        layer.path: sum(
            1 for word in words if word in {p.casefold() for p in PurePosixPath(layer.path).parts}
        )
        for layer in found
    }
    top = max(scores.values())
    best = [layer for layer in found if scores[layer.path] == top]
    return best[0] if top > 0 and len(best) == 1 else None


def _first_of_kind(
    name: str, kind: FolderKind, found: tuple[LayerInfo, ...], near: tuple[str, ...] = ()
) -> Target:
    layer = found[0]
    if len(found) == 1:
        return Target(layer, layer.path)
    nearest = _nearest(found, near)
    if nearest is not None:
        reason = (
            f"The team has more than one folder for {_KIND_WORDS[kind]}. The tool "
            f"puts {name} in {nearest.path}/, the folder with the name of what {name} reads"
        )
        plain = (
            f"Your project has more than one folder for this kind of model. {nearest.path}/ "
            f"has the name of the tables that {name} reads, so this tool put {name} there."
        )
        return Target(nearest, nearest.path, reason, plain)
    reason = (
        f"The team has more than one folder for {_KIND_WORDS[kind]}. The tool "
        f"puts {name} in {layer.path}/, the first folder by path"
    )
    plain = (
        f"Your project has more than one folder for this kind of model. So this tool put "
        f"{name} in the first folder by path, {layer.path}/."
    )
    return Target(layer, layer.path, reason, plain)


def _root(ctx: ProjectContext) -> str:
    """The first model-path, where a model goes when the team has no folder for it."""
    if not ctx.model_paths:
        raise ValueError(
            "the project context has no model-path. `context_from_map` reads at least "
            "one from dbt's map. This error is a dbtw bug."
        )
    return ctx.model_paths[0]


def placement_reason(
    name: str,
    placement: Placement,
    target: Target,
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
) -> str:
    """The rule that placed `name`, in dbt's own terms. Only that rule.

    `target` is the folder that this conversion proposes. Listing all three
    rules was the first shape of this, and it left the reader to work out
    which one applied to the model in front of them.

    When `target` is not a team folder of the kind that the rule found (the
    team has no such folder), the text says only what kind of model the rule
    found. `target.reason` then says where the model goes and why. A text
    that proposes "a folder for middle models" and then says that the team
    has no such folder contradicts itself.
    """
    graph = "The tool reads the dependency graph of the models that it builds"
    own_kind = target.layer is not None and target.layer in folders[placement.kind]
    words = "a middle model" if placement.kind == "middle" else "an end model"
    if own_kind:
        kind_folder = "middle models" if placement.kind == "middle" else "end models"
        found = f"the tool proposes a folder for {kind_folder}, {target.folder}/"
    else:
        found = f"{name} looks like {words}"
    if placement.rule in ("joins_read", "joins_unread"):
        if placement.tables > 1:
            read = f"{name} reads {placement.tables} tables that the tool does not build"
        else:
            read = f"{name} reads one table that the tool does not build {placement.reads} times"
        combined = (
            f"{read}, and no model that the tool builds. A clean-up model reads one raw table "
            f"one time and combines nothing, so {name} is not a clean-up model"
        )
        if placement.rule == "joins_read":
            proposal = f"Other models that the tool builds read {name}, so {found}"
        else:
            proposal = f"No model that the tool builds reads {name}, so {found}"
        return f"{graph}. {combined}. {proposal}"
    if placement.rule in ("groups_read", "groups_unread"):
        grouped = (
            f"{name} groups the rows of the table that it reads, with GROUP BY, DISTINCT or a "
            f"function such as SUM. A clean-up model keeps one row for each row of its raw "
            f"table, so {name} is not a clean-up model"
        )
        if placement.rule == "groups_read":
            proposal = f"Other models that the tool builds read {name}, so {found}"
        else:
            proposal = f"No model that the tool builds reads {name}, so {found}"
        return f"{graph}. {grouped}. {proposal}"
    _refuse_unasked(name, placement)
    if placement.rule == "reads_project_models":
        return (
            f"{graph}. {name} reads a model that the project already has, and no model that "
            f"the tool builds reads {name}. A model that reads a model is not a clean-up "
            f"model. So {found}. A middle model looks the same until the model that reads "
            "it exists"
        )
    return (
        f"{graph}. {name} reads models that the tool builds, and no model that the tool "
        f"builds reads {name}. So {found}. A middle model looks the same until the "
        "model that reads it exists"
    )


def _refuse_unasked(name: str, placement: Placement) -> None:
    """Only a guessed placement is asked about, so only a guessed placement
    has a reason to show. The other two rules are facts and record nothing."""
    if not placement.asked:
        raise ValueError(
            f"{name} was placed by the {placement.rule} rule, which asks no question. "
            "Only a guessed placement has a reason to show. This error is a dbtw bug."
        )


def placement_plain(name: str, placement: Placement) -> str:
    """The rule that placed `name`, for a reader who has never used dbt."""
    guess = (
        f"That place is a guess about how you will use {name}. You know that better than "
        "this tool does."
    )
    return f"{_rule_plain(name, placement)} {guess}"


def fallback_plain(name: str, placement: Placement, target: Target) -> str:
    """The rule that placed `name`, and why the model is in `target`.

    The project has no folder, or one folder only, for the places the rule
    could propose, so there was no question to ask. Without this the reader
    saw a model that combines tables in a folder that the glossary says holds
    no joins, and nothing on the screen said why.
    """
    return (
        f"{_rule_plain(name, placement)} {target.plain} To use another place, move the "
        "file to another folder of the project."
    )


def _rule_plain(name: str, placement: Placement) -> str:
    found = "This tool found the place from what reads what."
    end = f"So {name} looks like the end of the chain, where people query the result."
    middle = f"So {name} looks like a step in the middle of the chain."
    if placement.rule in ("joins_read", "joins_unread"):
        if placement.tables > 1:
            read = f"{name} combines {placement.tables} tables that the tool does not build."
        else:
            read = (
                f"{name} reads one table that the tool does not build {placement.reads} "
                "times, and combines the rows."
            )
        why = f"{read} A model that only tidies one table does not combine rows."
        if placement.rule == "joins_read":
            where = f"Other models here read {name}. {middle}"
        else:
            where = f"Nothing here reads {name}. {end}"
    elif placement.rule in ("groups_read", "groups_unread"):
        why = (
            f"{name} adds up the rows of the table that it reads. "
            "A model that only tidies one table keeps each row."
        )
        if placement.rule == "groups_read":
            where = f"Other models here read {name}. {middle}"
        else:
            where = f"Nothing here reads {name}. {end}"
    elif placement.rule == "reads_project_models":
        why = f"{name} reads a model that your project already has."
        where = f"Nothing here reads {name}. {end}"
    else:
        _refuse_unasked(name, placement)
        why = f"{name} reads other models that the tool builds."
        where = f"Nothing here reads {name}. {end}"
    return f"{found} {why} {where}"


def folder_options(
    folders: Mapping[FolderKind, tuple[LayerInfo, ...]],
    placement: Placement,
    own: str | None = None,
) -> tuple[Option, ...]:
    """The team folders a model placed by `placement` could go in.

    Empty unless the placement is a guess. A guess is between a middle model
    and an end model, so the options are the middle folders and then the end
    folders of the team, each in path order. A clean-up folder is never
    offered: a model that combines rows is not a clean-up model. Fewer than
    two options is no question (`folder_question`).

    Each option names the folder path, and carries it in `Option.folder`,
    which is the identity of the answer (`Option.answer_id`).

    `own` is the materialization the model carries wherever it is put, or
    None when it takes the default of whichever folder it lands in. See
    `_effect`.
    """
    if not placement.asked:
        return ()
    middles = tuple(middle_folder_option(layer, own) for layer in folders["middle"])
    ends = tuple(end_folder_option(layer, own) for layer in folders["end"])
    return middles + ends


def _final(layer: LayerInfo, own: str | None) -> str | None:
    """The materialization a model takes in `layer`: its own, or else the
    layer's detected default. None when neither is known."""
    return own or layer.materialization


def _effect(layer: LayerInfo, own: str | None) -> str:
    """What dbt will do with a model placed in `layer`, in dbt's own terms.

    `own` is the materialization the model carries wherever it is put, and it
    is why this takes an argument rather than reading the layer alone. A
    layer's materialization is its *default*, and a model that names one of
    its own keeps it wherever it is put -- an incremental model moved into a
    folder that defaults to ephemeral is still incremental. Saying otherwise
    was the first shape of this, and it put "materialized as ephemeral" on a
    button that produced an incremental model: an option promising a thing the
    conversion would not do, which is the one sentence on a screen that
    cannot be allowed to be wrong.

    The reverse holds too. A model that takes its layer's default (`own` is
    None) takes the default of the layer it lands in, so the option names
    that layer's materialization, not the one where the model was proposed.

    Whole sentences, with a capital and a full stop, because an answer card
    shows this text on its own.
    """
    materialization = _final(layer, own)
    named = f", with the {layer.prefix} prefix in its name" if layer.prefix else ""
    written = f"The tool writes the model to {layer.path}/{named}."
    if materialization is None:
        return f"{written} The model is materialized as the project's default."
    if materialization == "ephemeral":
        return (
            f"{written} The model is materialized as ephemeral, so dbt builds no relation for it."
        )
    return f"{written} The model is materialized as {materialization}."


# What a reader calls the thing dbt builds for each materialization. An
# incremental model builds a table. Ephemeral builds nothing and is worded on
# its own. A materialization this map does not name (no default detected, or
# a custom one) is "table or view", which is the most that is known.
_BUILDS = {"table": "table", "incremental": "table", "view": "view"}


def middle_folder_option(layer: LayerInfo, own: str | None = None) -> Option:
    """Put the model in a middle folder of the team: one whose models read
    models and are read by models.

    `own` is the materialization the model already carries, if any; see
    `_effect`. The plain text names what dbt builds for the model there, so
    an ephemeral model is not called a table.
    """
    lead = "A model here does the work that other models read: joins, filters and calculations."
    materialization = _final(layer, own)
    if materialization == "ephemeral":
        plain = (
            f"{lead} dbt builds no table or view for this model. Each model that reads it "
            "runs its SELECT inside its own SQL."
        )
    else:
        builds = _BUILDS.get(materialization or "", "table or view")
        plain = f"{lead} This {builds} is not the one that you would send a colleague to."
    return Option(
        label=f"put it in {layer.path}/",
        effect=_effect(layer, own),
        kind="folder",
        plain=plain,
        folder=layer.path,
    )


def end_folder_option(layer: LayerInfo, own: str | None = None) -> Option:
    """Put the model in an end folder of the team: one whose models no model reads.

    `own` is the materialization the model already carries, if any; see
    `_effect`. An ephemeral model at the end of the chain is a model nobody
    can query, and the plain text says so in place of the promise a table
    makes.
    """
    materialization = _final(layer, own)
    if materialization == "ephemeral":
        plain = (
            "A model here is usually the one that other people query. But dbt builds no "
            "table or view for this model, so nobody can query it. To let people query "
            "it, build it as a view or a table."
        )
    else:
        builds = _BUILDS.get(materialization or "", "table or view")
        plain = (
            f"A model here is the {builds} that other people query. The {builds} is a "
            f"promise that you make to them. So the {builds} needs a name and a shape "
            "that you are willing to keep."
        )
    return Option(
        label=f"put it in {layer.path}/",
        effect=_effect(layer, own),
        kind="folder",
        plain=plain,
        folder=layer.path,
    )


def folder_question(name: str, options: tuple[Option, ...]) -> str:
    """The question to ask about `name`, or "" when there is nothing to ask.

    Empty when the project has fewer than two folders to choose between: a
    question offering one answer is not a question, and putting one on a
    screen teaches a reader that the screens ask things that do not matter.
    """
    if len(options) < 2:
        return ""
    return f"Which folder does {name} belong in?"


def source_option(table: str) -> Option:
    """Declare the table as this project's own source. The default.

    The effect does not say that the project already declares the table: on
    the screen where this is asked, the declaration is a proposal of this
    conversion, and the project may have no sources file yet.
    """
    return Option(
        label=f"declare {table} as my source",
        effect=(
            f"The model reads {table} with source(), as a raw table of this project. So "
            "the model depends on the raw table, and on no other project."
        ),
        kind="source",
        plain=(
            "Your project names the raw table itself and reads directly from it. "
            "Nothing that you build depends on the work of another person."
        ),
    )


def cross_ref_option(project: str, model: str) -> Option:
    """Read the table from another project's model instead.

    dbt's two-argument `ref('project', 'model')`. What it buys and what it
    costs are both in `effect`, because they are one fact: their model's
    tests and lineage come with it, and so do their changes.
    """
    return Option(
        label=f"read it from {project}",
        effect=(
            f"The model reads the table with ref('{project}', '{model}'), not with "
            f"source(). The model then inherits the tests and lineage of {project} "
            f"for the table. The model also inherits the changes that {project} "
            "makes to the table."
        ),
        kind="cross_ref",
        plain=(
            "Another team already cleaned this table in their own project. "
            "You read their finished version instead of the raw table. "
            "So you get their fixes and also their mistakes."
        ),
    )
