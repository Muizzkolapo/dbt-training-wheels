"""What every guide page may say, and the `code` filter of its engine prose.

Spec 16.1.4 and plan S4c "Global Constraints": every sentence on a guide page
comes from `dbtw.core.copy` (`data-copy`), the glossary (`data-term`,
`data-teach`), project data (`data-project`), or an engine `Decision` field
(`data-engine`). `test_no_screen_authors_a_sentence` renders every template
under `templates/guide/` and checks each page against that rule.
"""

from __future__ import annotations

import re
from pathlib import Path

import flask
from jinja2 import Template
from tests.unit.web.test_guide_add_files import _clean
from tests.unit.web.test_guide_add_start import PASTE, _post, _state, _work
from tests.unit.web.test_guide_add_start import guide as guide  # noqa: F401  (fixture)
from tests.unit.web.test_guide_add_turn import _build, _say_open, _write_all
from tests.unit.web.test_guide_routes import El, Guide, has, page_body, parse, squash, tour_urls

import dbtw.web
from dbtw.core import copy
from dbtw.core.exists import ExistingMeasure
from dbtw.web import guide_add, guide_cards
from dbtw.web.guide_text import code_spans

TEMPLATES = Path(str(dbtw.web.__file__)).parent / "templates"
CLOSE = "/guide/add/close"
MARKED = ("data-copy", "data-term", "data-project", "data-teach", "data-engine")


# ---------------------------------------------------------------- the code filter


def test_a_backticked_span_is_shown_as_code() -> None:
    assert str(code_spans("Give `--dialect postgres` to read it.")) == (
        "Give <code>--dialect postgres</code> to read it."
    )


def test_a_lone_backtick_stays_as_text() -> None:
    """A backtick with no partner opens no span: engine text can quote back
    what a person typed, and a backtick they typed is text."""
    assert str(code_spans("models/o`dd")) == "models/o`dd"
    assert str(code_spans("`a` and o`dd")) == "<code>a</code> and o`dd"


def test_two_backticks_together_are_text_not_an_empty_code_span() -> None:
    assert str(code_spans("a `` b")) == "a `` b"
    assert str(code_spans("`x` and `` and `y`")) == "<code>x</code> and `` and <code>y</code>"


def test_the_text_round_a_span_is_escaped() -> None:
    assert str(code_spans("<b> `<i>`")) == "&lt;b&gt; <code>&lt;i&gt;</code>"


def test_the_guide_templates_have_the_code_filter(guide: Guide) -> None:
    app = guide.client.application
    template: Template = app.jinja_env.from_string("{{ text | code }}")
    assert template.render(text="a `b`") == "a <code>b</code>"


# ---------------------------------------------------------------- every page


def _engine_corpus(guide: Guide) -> str:
    """Every engine string that the add pages can show for the work, joined.

    The Decision fields of the conversion, the column prompts, and the step
    text of each model's SQL page. Backticks are removed, as the `code` filter
    shows them.
    """
    work = _work(guide)
    assert work.session is not None
    view = work.session.view()
    texts: list[str] = []
    for decision in view.change.decisions:
        texts += [
            decision.question,
            decision.plain_question,
            decision.reason,
            decision.plain_reason,
            decision.action,
        ]
        for option in decision.options:
            texts += [option.label, option.effect, option.plain, option.columns_prompt]
    for prompts in view.prompts.values():
        texts += list(prompts.values())
    # The `n` of a sql page names its model (`guide_cards.number`): take it
    # from the page list.
    for n in (n for page, n in guide_add.instances(work) if page.key == "sql"):
        data = guide_cards.sql_data(work, n, _state(guide))
        texts += [part.says for part in data["parts"]]  # type: ignore[attr-defined]
    return "\n".join(squash(text.replace("`", "")) for text in texts if text)


def _check(url: str, root: El, corpus: str) -> None:
    for element in root.all(has("data-copy")):
        name = element.attrs["data-copy"]
        assert copy.pattern(name).fullmatch(squash(element.text())), (url, name)
    # Short labels stay (a target name in a list, "OK"); no run reaches four words.
    loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in MARKED)))
    assert not re.search(r"\w+ \w+ \w+ \w+", loose), (url, loose)
    for element in page_body(root).all(has("data-engine")):
        run = squash(element.text())
        assert run, url
        assert run in corpus, (url, run)


def test_no_screen_authors_a_sentence(guide: Guide) -> None:
    """Every guide template renders in this test, and no page writes a
    sentence of its own: text outside the markers has no run of four words, each
    `data-copy` element holds its copy text, and each `data-engine` run is a
    string the engine produced for this work. The add pages have a stricter
    check of their own: no letter at all outside the markers
    (`test_*_say_only_copy_and_declared_terms`)."""
    app = guide.client.application
    rendered: set[str] = set()

    def seen(_sender: object, template: Template, **_extra: object) -> None:
        assert template.name is not None
        rendered.add(template.name)

    flask.template_rendered.connect(seen, app)
    try:
        pages: list[tuple[str, El]] = []
        # The setup check with its state folder box, and the home page.
        state_page = _post(guide, "/guide/setup/state", {"state_dir": ""}, status=200)
        pages.append(("/guide/setup/state", parse(state_page)))
        pages += [(url, guide.get(url)) for url in ("/guide/setup", "/guide/", *tour_urls(guide))]
        # Every page of the add job, after a whole run of the job.
        pages.append((PASTE, guide.get(PASTE)))
        _clean(guide)
        _write_all(guide)
        _build(guide)
        corpus = _engine_corpus(guide)
        work = _work(guide)
        for page, n in guide_add.instances(work):
            url = f"/guide/add/{page.key}" + (f"?n={n}" if page.repeat is not None else "")
            if page.key == "dashboards":
                # The dashboards page opens after the person commits, pushes
                # and says that the pull request is open (persona round 6, X2).
                _say_open(guide)
            pages.append((url, guide.get(url)))
        # The close page, before and after its action. guide_shop has no team
        # model with a measure of the work, so the work gets one, as the area
        # page keeps it (`test_guide_add_close` walks it with a real close model).
        work.close = ExistingMeasure(
            "fct_orders", "models/marts/marketing/fct_orders.sql", "sum(amount)"
        )
        pages.append((CLOSE, guide.get(CLOSE)))
        _post(guide, CLOSE, {})
        pages.append((CLOSE, guide.get(CLOSE)))
    finally:
        flask.template_rendered.disconnect(seen, app)

    on_disk = {
        path.relative_to(TEMPLATES).as_posix() for path in (TEMPLATES / "guide").rglob("*.html")
    }
    # A base or an included template renders through the page that uses it.
    used = rendered | {"guide/frame.html", "guide/page.html", "guide/state.html"}
    used |= {"guide/turn/_parts.html"}
    assert on_disk <= used, sorted(on_disk - used)
    assert {
        "guide/add/card.html",
        "guide/add/close.html",
        "guide/add/file.html",
        "guide/turn/commit.html",
    } <= rendered
    for url, root in pages:
        _check(url, root, corpus)


def test_the_check_sees_a_sentence_a_template_would_have_written(guide: Guide) -> None:
    """The check above, shown failing: a sentence outside the markers, and a
    sentence marked as engine prose that the engine never wrote."""
    _clean(guide)
    corpus = _engine_corpus(guide)
    html = guide.client.get("/guide/add/sql?n=0").get_data(as_text=True)
    _check("sql", parse(html), corpus)
    for planted in (
        "<p>This page shows what your SQL does.</p>",
        "<p><span data-engine>This page shows what your SQL does.</span></p>",
    ):
        salted = parse(html.replace("data-page>", "data-page>" + planted, 1))
        try:
            _check("sql", salted, corpus)
        except AssertionError:
            continue
        raise AssertionError(f"the check did not see {planted}")
