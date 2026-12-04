"""Each copy text names only the terms that its page may use (spec 16.1.4).

`check_job` holds the rule for the page declarations: a page uses only the
terms that an earlier page taught. This test holds the copy texts to the same
declarations. A text that a page shows may name only the page's own term and
the terms that the page declares in `uses`. The rendered-page tests check the
states that they open; this test checks every text that a page can show, also
the states that are hard to open (a refused action, open work).

The texts come from two places. A template says a literal key, or a key with a
fixed prefix: the test reads them from the template. Python code says a key on
the page of its handler: `SAID_BY_CODE` lists those keys and their pages, and
the test checks that each key is still in its module.

Not checked here: the frame (spec 16.1.7: frame, not page content), the setup
and home screens (no job page), and the rule pages of the tour, whose term the
rendered rule decides (`test_rendered_terms_match_declared_terms`).
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterator
from pathlib import Path

import dbtw.core.gitops
import dbtw.core.ingest.classifier
import dbtw.web
import dbtw.web.guide_files
from dbtw.core import copy
from dbtw.core.guide.pages import ADD_PAGES, FILE_PAGES, JOBS, Page
from dbtw.core.teach import GUIDE_TERMS, terms_in

GUIDE = Path(str(dbtw.web.__file__)).parent / "templates" / "guide"
PAGES = {page.key: page for job in JOBS for page in job.pages}
_ADD = {page.key: page for page in ADD_PAGES}

# Keys that Python code says on a page, the module that says each one, and
# the pages where the text can show.
SAID_BY_CODE: dict[str, tuple[object, tuple[Page, ...]]] = {
    # `start_branch` refuses a tree with changes; the branch page shows it.
    "git.fail.dirty": (dbtw.core.gitops, (_ADD["branch"],)),
    # The check of the whole set before the first write, on any file page.
    "page.add.name_taken": (dbtw.web.guide_files, FILE_PAGES),
    # An engine reason of the paste page: the SQL makes a table that cannot be a model.
    "engine.bad_model_name": (dbtw.core.ingest.classifier, (_ADD["paste"],)),
}

_SAY = re.compile(r'say\(\s*"([^"]+)"(\s*~)?')
_IMPORT = re.compile(r'(?:from|import|include)\s+"guide/([^"]+)"')
_NOT_A_PAGE = {"frame.html", "page.html", "home.html", "setup.html", "state.html"}


def _keys(template: str) -> Iterator[str]:
    """Each copy key that `template` says, with the templates that it imports."""
    source = (GUIDE / template).read_text(encoding="utf-8")
    for key, joined in _SAY.findall(source):
        if joined:
            yield from (k for k in copy.COPY if k.startswith(key))
        else:
            yield key
    for imported in _IMPORT.findall(source):
        if imported not in _NOT_A_PAGE:
            yield from _keys(imported)


def _allowed(page: Page) -> set[str]:
    return set(page.uses) | ({page.teaches} if page.teaches else set())


def _fixed_words(key: str) -> str:
    """The text `key` without its placeholders: a value is project data, not a term."""
    return " ".join(literal for literal, *_ in string.Formatter().parse(copy.COPY[key]))


def _misused(key: str, pages: tuple[Page, ...]) -> list[tuple[str, str, list[str]]]:
    used = {term.name for term in terms_in(_fixed_words(key), GUIDE_TERMS)}
    return [
        (page.key, key, sorted(used - _allowed(page))) for page in pages if used - _allowed(page)
    ]


def _template_texts() -> Iterator[tuple[str, tuple[Page, ...]]]:
    for template in sorted({page.template for page in PAGES.values()}):
        pages = tuple(page for page in PAGES.values() if page.template == template)
        for key in set(_keys(template)):
            # The rendered rule decides the term of a rule page.
            if any(page.repeat == "rule" for page in pages) and key.startswith("page.tour.rule."):
                continue
            yield key, pages


def test_every_template_text_names_only_the_terms_of_its_page() -> None:
    checked = list(_template_texts())
    assert len(checked) > 100
    misused = [m for key, pages in checked for m in _misused(key, pages)]
    assert misused == []


def test_every_text_said_by_code_names_only_the_terms_of_its_page() -> None:
    misused = [m for key, (_, pages) in SAID_BY_CODE.items() for m in _misused(key, pages)]
    assert misused == []


def test_each_text_said_by_code_is_still_said_by_its_module() -> None:
    for key, (module, _) in SAID_BY_CODE.items():
        source = Path(str(getattr(module, "__file__", ""))).read_text(encoding="utf-8")
        assert f'"{key}"' in source, (key, module)


def test_the_check_finds_a_term_that_the_page_does_not_declare() -> None:
    """The check fails on a text that names an undeclared term: the paste
    page declares no term, and this text names "model"."""
    assert _misused("page.area_pick.lead", (_ADD["paste"],)) == [
        ("paste", "page.area_pick.lead", ["model"])
    ]
