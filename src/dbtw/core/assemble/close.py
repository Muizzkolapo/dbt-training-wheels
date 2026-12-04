"""The `ref()` and `source()` calls in model code, and team code read as SQL. Pure.

`REF` and `SOURCE` match the two Jinja calls that the checks read in model
code: `{{ ref('x') }}` and `{{ source('s', 't') }}`. The reuse check
(`reuse.py`) and the measure check (`dbtw.core.exists`) use these two
definitions, and no copy.

`plain_code` writes a team model's code as plain SQL: `ref('x')` becomes `x`
and `source('s', 't')` becomes `s.t`. Any other Jinja (`{{`, `{%`, `{#`)
stops it: a macro can write any SQL, and the checks do not guess what it
writes.
"""

from __future__ import annotations

import re

REF = re.compile(r"\{\{\s*ref\(\s*(['\"])(?P<name>[^'\"]+)\1\s*\)\s*\}\}")
SOURCE = re.compile(
    r"\{\{\s*source\(\s*(['\"])(?P<source>[^'\"]+)\1\s*,\s*(['\"])(?P<table>[^'\"]+)\3\s*\)\s*\}\}"
)
_OTHER_JINJA = re.compile(r"\{\{|\{%|\{#")


def plain_code(code: str) -> str | None:
    """The code with ref and source written as table names, or None when
    other Jinja remains."""
    out = SOURCE.sub(lambda m: f"{m['source']}.{m['table']}", code)
    out = REF.sub(lambda m: m["name"], out)
    return None if _OTHER_JINJA.search(out) else out
