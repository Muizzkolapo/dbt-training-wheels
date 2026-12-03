"""The naming prefix of a group of models, one rule for the old walk and the guide.

A prefix is the first word of a model name and its underscore: `stg_` in
`stg_shop__orders`. The word has lower-case letters only. The old walk reads
it from the context (`dbtw.core.context.from_map`), and the guide reads it from
the project map (`dbtw.core.projectmap`). Both use these functions, so the two
cannot find a different prefix for the same folder.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_PREFIX = re.compile(r"^([a-z]+_)")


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
