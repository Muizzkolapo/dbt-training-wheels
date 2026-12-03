"""The questions of a conversion, grouped by the model each is about. Pure."""

from __future__ import annotations

from dbtw.core.assemble.types import ProjectChange
from dbtw.core.passes.types import Decision


def cards_by_model(change: ProjectChange) -> tuple[tuple[str, tuple[Decision, ...]], ...]:
    """The tier-2 questions, one group per model, in the model order of the script.

    A group is `(model name, its questions)` and keeps the order of
    `change.decisions`. A model with no question has no group. A question that
    belongs to no one model (`Decision.model` is None: a script variable, a
    table that another project builds) goes in one final group named "".
    That group exists only when such a question exists. A consumer shows it
    after the model groups, under a heading about the script as a whole and
    not about a model.
    """
    asked = [d for d in change.decisions if d.tier == 2 and d.question]
    groups: list[tuple[str, tuple[Decision, ...]]] = []
    for model in change.models:
        own = tuple(d for d in asked if d.model == model.name)
        if own:
            groups.append((model.name, own))
    loose = tuple(d for d in asked if d.model is None)
    if loose:
        groups.append(("", loose))
    return tuple(groups)
