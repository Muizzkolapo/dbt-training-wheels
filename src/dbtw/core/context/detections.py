"""The detection rows of a ProjectContext, one builder for each kind of row.

The builders take the facts of a layer (its model names, its folder, its
materialization). They do not read files. `from_map` calls them.
"""

from __future__ import annotations

from dbtw.core.context.types import Detection
from dbtw.core.prefix import name_prefix


def layer_models(layer_name: str, layer_path: str, at_root: bool) -> str:
    """The models of one layer, named for a reader: "staging models".

    The layer at a model-path root (`at_root`) is called "root" inside this
    tool. That name is not a folder a reader can find, so those models are
    named by their folder. A team folder that is called `root` is not at a
    model-path root, and is named as every other folder is.
    """
    if at_root:
        return f"models directly in {layer_path}"
    return f"{layer_name} models"


def prefix_detection(
    stems: list[str], layer_name: str, layer_path: str, at_root: bool
) -> Detection:
    """One Detection for a layer's naming prefix, per the rule in the RFC (§7).

    The key uses the layer PATH ("models/staging"), which is the identity of
    a layer: two model-paths can hold folders of one name. The label uses
    the name, and the evidence cites the path.
    """
    key = f"layer.{layer_path}.prefix"
    label = f"Prefix of {layer_models(layer_name, layer_path, at_root)}"
    if len(stems) == 1:
        return Detection(
            key=key,
            label=label,
            status="undetermined",
            value=None,
            evidence=f"only one model in {layer_path} — not enough to infer a prefix",
        )
    tokens = {name_prefix(s) for s in stems}
    if tokens == {None}:
        return Detection(
            key=key,
            label=label,
            status="detected",
            value=None,
            evidence=f"no prefix — 0 of {len(stems)} models in {layer_path} use one",
        )
    if len(tokens) == 1:
        (prefix,) = tokens
        return Detection(
            key=key,
            label=label,
            status="detected",
            value=prefix,
            evidence=f"{prefix} — from {len(stems)} of {len(stems)} models in {layer_path}",
        )
    return Detection(
        key=key,
        label=label,
        status="undetermined",
        value=None,
        evidence=f"mixed prefixes in {layer_path} ({', '.join(sorted(stems))})",
    )


def materialization_detection(
    layer_name: str, layer_path: str, mat: str | None, at_root: bool
) -> Detection:
    """One Detection for the materialization of a layer."""
    key = f"layer.{layer_path}.materialization"
    label = f"Materialization of {layer_models(layer_name, layer_path, at_root)}"
    if mat is not None:
        return Detection(
            key=key,
            label=label,
            status="detected",
            value=mat,
            evidence=(
                f"from the materialization set in the project files for the models in {layer_path}"
            ),
        )
    return Detection(
        key=key,
        label=label,
        status="undetermined",
        value=None,
        evidence=f"the models in {layer_path} have no one set materialization",
    )
