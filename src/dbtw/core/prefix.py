"""The naming prefix of a group of models, one rule for the engine and the guide.

A prefix is the first word of a model name and its underscore: `stg_` in
`stg_shop__orders`. The word has lower-case letters only. The engine reads
it from the context (`dbtw.core.context.from_map`), and the guide reads it from
the project map (`dbtw.core.projectmap`). Both use these functions, so the two
cannot find a different prefix for the same folder.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_PREFIX = re.compile(r"^([a-z]+_)")

# What a prefix usually means in dbt teams, for the prefixes that have one
# usual meaning. A team can use a prefix in another way, so a text that says
# one of these also says that (persona round 4, U5: no page said what dim_
# and fct_ mean, and the prefix card asked for one). A noun phrase, so the
# engine and the tour each put it in their own sentence.
USUAL_MEANINGS: dict[str, str] = {
    "dim_": "a table of things, with one row for each customer or product",
    "fct_": "a table of events or measures, with one row for each order or payment",
}


def name_prefix(name: str) -> str | None:
    """The prefix of one model name, or None when the name has no prefix."""
    found = _PREFIX.match(name)
    return found.group(1) if found else None


def shared_prefix(names: Sequence[str]) -> str | None:
    """The prefix that each name has, or None.

    None also when there are fewer than two names: one name is not enough to
    know the prefix of a folder.
    """
    if len(names) < 2:
        return None
    prefixes = {name_prefix(name) for name in names}
    if len(prefixes) != 1:
        return None
    (prefix,) = prefixes
    return prefix


def several_prefixes(names: Sequence[str]) -> tuple[str, ...]:
    """The prefixes of `names` when the names do not all start with one prefix.

    Empty when every name has the same prefix, or when no name has one. A
    name with no prefix beside `fct_` names makes the names several too, and
    the result then holds only `fct_`. Sorted.
    """
    each = {name_prefix(name) for name in names}
    if len(each) < 2:
        return ()
    return tuple(sorted(prefix for prefix in each if prefix is not None))
