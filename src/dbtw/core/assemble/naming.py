"""The name prefix question of a new model (spec 6.6.4). Pure.

A new model takes the prefix that the models of its folder use. When the
models of the folder use several prefixes (`fct_` and `dim_` in a marts
folder), the folder does not say which one the new model takes. The spec
gives no rule that maps a SQL shape to one of them, so this module asks, and
proposes no prefix. Until the person answers, the model keeps the name of the
script (persona round 3, finding T5).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence

from dbtw.core.context import LayerInfo
from dbtw.core.passes.types import Answer, Decision, Option, Subject

PREFIX_KEY = "assemble.prefix."


def prefix_option(prefix: str, name: str) -> Option:
    """Give the model `name` the prefix `prefix` of its folder."""
    final = f"{prefix}{name}"
    return Option(
        label=f"name it {final}",
        effect=(
            f"The model file is {final}.sql, and dbt builds {final}. Other models read "
            f"it with ref('{final}')."
        ),
        kind="prefix",
        plain=(
            f"The model gets the name {final}. Its name starts like the names of the "
            f"team models that start with {prefix}."
        ),
        prefix=prefix,
    )


def no_prefix_option(name: str) -> Option:
    """Keep the name `name` of the script, with no prefix."""
    return Option(
        label=f"keep the name {name}",
        effect=(
            f"The model file is {name}.sql, and dbt builds {name}. The name starts with "
            "no prefix of the folder."
        ),
        kind="no_prefix",
        plain=(
            f"The model keeps the name {name} from your script. Its name does not start "
            "like the names of the other models in this folder."
        ),
    )


def prefix_question(
    name: str,
    layer: LayerInfo,
    models: Sequence[str],
    prefixes: Sequence[str],
    answers: Mapping[str, Answer],
) -> tuple[str, Decision]:
    """The final name of the draft `name`, and the question that asks its prefix.

    `models` are the names of the team models in the folder `layer`, and
    `prefixes` are the prefixes that they use (`prefix.several_prefixes`).
    The options are one for each prefix, then "keep the name". The answer
    that stands is "keep the name": this question proposes no prefix.

    An answer that no option carries cannot arrive here: `answer_for`
    refuses it, and `assemble` refuses a label that no option carries.
    """
    options = (*(prefix_option(p, name) for p in prefixes), no_prefix_option(name))
    keep = options[-1]
    listed = ", ".join(sorted(models))
    seen = (
        f"the models in {layer.path}/ use more than one name prefix ({listed}). "
        f"Nothing in the SQL tells which prefix {name} takes"
    )
    decision = Decision(
        key=f"{PREFIX_KEY}{name}",
        tier=2,
        action=f"kept the name {name}, with no prefix",
        reason=f"{seen}. So this conversion proposes no prefix",
        plain_reason=(
            f"The team models in {layer.path}/ do not all start their names in the same "
            "way. The start of a name tells the team what kind of model it is. Only you "
            f"know which kind {name} is."
        ),
        source_file="",
        line_start=0,
        line_end=0,
        question=f"Which name prefix does {name} take?",
        plain_question=f"How should the name of {name} start?",
        options=options,
        chosen=keep.label,
        subject=Subject(table=name, columns=(), candidates=()),
    )
    answer = answers.get(decision.key)
    taken = next((o for o in options if answer is not None and o.label == answer.label), None)
    if taken is None or taken.kind == "no_prefix":
        return name, decision
    final = f"{taken.prefix}{name}"
    return final, dataclasses.replace(
        decision,
        action=f"renamed {name} to {final}, by the answer to this question",
        reason=(
            f"{seen}. This conversion proposed no prefix. The answer to this question "
            f"chose {taken.prefix}"
        ),
        chosen=taken.label,
    )
