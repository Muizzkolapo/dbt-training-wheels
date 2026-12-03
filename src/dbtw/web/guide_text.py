"""The copy text of a guide page, marked for the reader and for the tests.

`say` is the one way a guide module turns a copy key into markup: the guide
templates call it, and so does the code of a page that returns a refusal
(`guide_add`). It lives here, and not in `dbtw.web.guide`, because the page
modules are imported by `dbtw.web.guide`.
"""

from __future__ import annotations

import string
from collections.abc import Mapping

from markupsafe import Markup, escape

from dbtw.core import copy
from dbtw.core.teach import Term


def say(key: str, uses: Mapping[str, Term] | None = None, **values: object) -> Markup:
    """The copy text `key` in a `data-copy` element.

    Each placeholder value is project data in a `data-project` element. In the
    fixed words, the first use of each earlier term gets its meaning on hover.
    """
    out = Markup("")
    for literal, name, _spec, _conversion in string.Formatter().parse(copy.COPY[key]):
        out += _underline(literal, uses or {})
        if name is not None:
            out += Markup('<span data-project="name">{}</span>').format(values[name])
    return Markup('<span data-copy="{}">{}</span>').format(key, out)


def _underline(text: str, uses: Mapping[str, Term]) -> Markup:
    """`text` with the first use of each term in `uses` marked."""
    lowered = text.lower()
    spans: list[tuple[int, int, Term]] = []
    for term in uses.values():
        found = [(lowered.find(s.lower()), s) for s in term.spellings]
        found = [(at, s) for at, s in found if at >= 0]
        if found:
            at, spelling = min(found)
            if all(at >= end or at + len(spelling) <= start for start, end, _ in spans):
                spans.append((at, at + len(spelling), term))
    out = Markup("")
    cursor = 0
    for start, end, term in sorted(spans, key=lambda s: s[0]):
        out += escape(text[cursor:start])
        out += Markup('<span class="t" data-term="{}" data-def="{}">{}</span>').format(
            term.name, term.plain.replace("`", ""), text[start:end]
        )
        cursor = end
    return out + escape(text[cursor:])
