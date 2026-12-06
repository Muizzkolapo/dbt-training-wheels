"""The frame of the add job: pages that come from the work, and repeated pages.

The add job has no list of pages of its own. `guide_add.instances` makes the
list from the person's work: one "sql" page for each model, one card page for
each question, one file page for each file. A repeated page has the URL
`/guide/<job>/<page>?n=<i>`, as the tour's rule page has. These tests drive
the Flask app over the `guide_shop` project, as `test_guide_routes` does.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
from pathlib import Path

import pytest
import yaml
from jinja2 import ChoiceLoader, DictLoader
from tests.unit.web.helpers import CHAINED_INSERTS
from tests.unit.web.test_guide_routes import El, Guide, _guide, has, page_body, parse, squash

from dbtw.core import copy
from dbtw.core.guide import TOUR_PAGES
from dbtw.core.projectmap import load_map
from dbtw.core.rules import detect_rules
from dbtw.web import Session
from dbtw.web.guide import GuideState
from dbtw.web.guide_add import AddWork, instances
from dbtw.web.guide_cards import cards
from dbtw.web.guide_turn import StartedBranch

PASTE = "/guide/add/paste"


@pytest.fixture
def guide(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Guide:
    made = _guide(guide_project, guide_manifest, tmp_path)
    made.ready()
    return made


def _state(guide: Guide) -> GuideState:
    state = guide.client.application.config["dbtw_guide"]
    assert isinstance(state, GuideState)
    return state


def _work(guide: Guide, tmp_path: Path, sql: str) -> AddWork:
    """Give the guide a work with a session over `sql`, a subject and a branch,
    as the paste, area and branch pages make one."""
    folder = tmp_path / "paste" / hashlib.sha256(sql.encode("utf-8")).hexdigest()[:12]
    folder.mkdir(parents=True)
    (folder / "pasted.sql").write_text(sql, encoding="utf-8")
    work = AddWork(
        session=Session(project=guide.project, sql=folder),
        sql_dir=folder,
        subject="Weekly",
        branch=StartedBranch("dbtw/weekly", None, ()),
    )
    _state(guide).add = work
    return work


def _hold_every_answer(work: AddWork) -> None:
    """Answer each card with the answer that the tool proposes.

    A card page after the first card with no answer does not open
    (`guide_cards.first_open`), so a test that opens a later card answers
    the earlier ones first.
    """
    session = work.session
    assert session is not None
    for decision in cards(work):
        chosen = next(o for o in decision.options if o.label == decision.chosen)
        session.answer(decision.key, chosen.answer_id)
    assert all(d.key in session.answers for d in cards(work))


def _location(guide: Guide, url: str, method: str = "get") -> str:
    response = getattr(guide.client, method)(url)
    assert response.status_code == 303, (url, response.status_code)
    return response.headers["Location"]


def _stub_templates(guide: Guide) -> None:
    """Test-only templates for the "sql" and card pages (Tasks 4 to 6 write the real ones).

    Each shows the instance position of its repeat as project data.
    """
    stub = (
        '{% extends "guide/page.html" %}{% block body %}'
        '<p data-project="repeat">{{ counter.number }} of {{ counter.total }}</p>'
        "{% endblock %}"
    )
    env = guide.client.application.jinja_env
    stubs = DictLoader({"guide/add/sql.html": stub, "guide/add/card.html": stub})
    assert env.loader is not None
    env.loader = ChoiceLoader([stubs, env.loader])


def _repeat(root: El) -> str:
    (element,) = root.all(has("data-project", "repeat"))
    return squash(element.text())


def _keys(work: AddWork) -> list[tuple[str, int]]:
    return [(page.key, n) for page, n in instances(work)]


def test_tour_rule_pages_number_the_rule_inside_the_rail_step(guide: Guide) -> None:
    """One counter (spec 16.1.8): the rail step, then the rule inside that step."""
    rules = detect_rules(load_map(guide.project, guide.manifest))
    assert len(rules) > 1, "the fixture must have more than one rule"
    steps = str(len(TOUR_PAGES))
    counters = ("guide.step.", "guide.part.", "guide.rule.", "guide.page.")
    for n in range(len(rules)):
        root = guide.get(f"/guide/tour/rule?n={n}")
        said = [
            (e.attrs["data-copy"], squash(e.text()))
            for e in root.all(has("data-copy"))
            if e.attrs["data-copy"].startswith(counters)
        ]
        assert said == [
            ("guide.step.position", copy.text("guide.step.position", number=steps, total=steps)),
            (
                "guide.part.rule.position",
                copy.text("guide.part.rule.position", number=str(n + 1), total=str(len(rules))),
            ),
        ]
    # A tour page of one page: the step only.
    root = guide.get("/guide/tour/folders")
    said = [e.attrs["data-copy"] for e in root.all(has("data-copy"))]
    assert "guide.step.position" in said
    assert not any(key.startswith("guide.part.") for key in said)
    guide.get(f"/guide/tour/rule?n={len(rules)}", 404)


def test_add_page_without_work_redirects_to_paste(guide: Guide, tmp_path: Path) -> None:
    # No work at all: the server restarted, or a second tab opened the URL.
    assert _state(guide).add is None
    for url in ("/guide/add/card_reuse?n=3", "/guide/add/area_pick", "/guide/add/build"):
        assert _location(guide, url) == PASTE
    assert _location(guide, "/guide/add/card_reuse?n=3", "post") == PASTE
    assert _location(guide, "/guide/add/build", "post") == PASTE
    # The paste page opens, and from then on the work exists without a session.
    guide.get(PASTE)
    work = _state(guide).add
    assert work is not None and work.session is None
    assert _location(guide, "/guide/add/sql?n=0") == PASTE
    assert _keys(work) == [("paste", 0), ("area_pick", 0)]
    # A page that the add job does not declare is not found, work or not.
    guide.get("/guide/add/folders", 404)
    guide.get("/guide/add/x", 404)


def test_add_n_out_of_range_is_404(guide: Guide, tmp_path: Path) -> None:
    work = _work(guide, tmp_path, CHAINED_INSERTS)
    keys = _keys(work)
    # Two models, each with its append question and its key card. The end
    # model goes in models/marts/marketing (dim_ and fct_ models), so it also
    # has its prefix card.
    assert [k for k in keys if k[0] == "sql"] == [("sql", 0), ("sql", 1)]
    cards = [k for k in keys if k[0].startswith("card_")]
    assert cards == [
        ("card_incremental", 0),
        ("card_key", 1),
        ("card_incremental", 2),
        ("card_other", 3),
        ("card_key", 4),
    ]
    for url in (
        "/guide/add/sql?n=2",
        "/guide/add/card_key?n=5",
        "/guide/add/card_key?n=-1",
        "/guide/add/card_key?n=x",
        f"/guide/add/file_model?n={len([k for k in keys if k[0].startswith('file_')])}",
    ):
        guide.get(url, 404)
    response = guide.client.post("/guide/add/card_key?n=5")
    assert response.status_code == 404


def test_add_n_with_the_wrong_page_key_is_404(guide: Guide, tmp_path: Path) -> None:
    work = _work(guide, tmp_path, CHAINED_INSERTS)
    _stub_templates(guide)
    _hold_every_answer(work)
    assert ("card_incremental", 0) in _keys(work)
    assert ("card_key", 1) in _keys(work)
    # The page of the instance at n opens: the same URLs with the right key.
    # The two sql pages and the five cards are the seven pages of one step.
    assert _repeat(guide.get("/guide/add/card_incremental?n=0")) == "3 of 7"
    assert _repeat(guide.get("/guide/add/card_key?n=1")) == "4 of 7"
    assert _repeat(guide.get("/guide/add/sql?n=1")) == "2 of 7"
    guide.get("/guide/add/card_key?n=0", 404)
    guide.get("/guide/add/card_reuse?n=0", 404)
    guide.get("/guide/add/card_incremental?n=1", 404)
    guide.get("/guide/add/sql?n=", 404)
    # A page that does not repeat has one instance: n=0 only.
    guide.get("/guide/add/area_pick?n=1", 404)


def test_rail_shows_one_step_for_a_repeated_page(guide: Guide, tmp_path: Path) -> None:
    # The tour: one step for the rule page, whatever the number of rules.
    rules = detect_rules(load_map(guide.project, guide.manifest))
    root = guide.get("/guide/tour/rule?n=1")
    steps = root.all(has("data-step"))
    assert [s.attrs["data-state"] for s in steps] == ["done"] * 6 + ["current"]
    assert len(steps) == len(TOUR_PAGES) < len(TOUR_PAGES) - 1 + len(rules)
    # The add job: the two "sql" pages and all the card pages, of every
    # kind, show as one step, and all the file pages as one step
    # (spec 16.1.8).
    work = _work(guide, tmp_path, CHAINED_INSERTS)
    grouped = {"sql_card": "page.sql_card.step", "file": "page.file.step"}
    of_repeat = {"model": "sql_card", "card": "sql_card", "file": "file"}
    seen: list[str] = []
    titles_of: dict[str, str] = {}
    for page, _n in instances(work):
        step = of_repeat.get(page.repeat or "", page.key)
        if step not in seen:
            seen.append(step)
            titles_of[step] = grouped.get(step, page.title)
    assert "sql_card" in seen and "file" in seen
    root = guide.get(PASTE)
    steps = root.all(has("data-step"))
    titles = [squash(s.text()) for s in steps]
    assert titles == [f"{i} {copy.text(titles_of[key])}" for i, key in enumerate(seen, 1)]
    assert len(steps) < len(instances(work))
    assert [s.attrs["data-state"] for s in steps] == ["current"] + ["locked"] * (len(seen) - 1)
    links = [a.attrs["href"] for s in steps for a in s.all(lambda e: e.tag == "a")]
    assert links == []
    # A done repeated step links to its first instance.
    _stub_templates(guide)
    _hold_every_answer(work)
    root = guide.get("/guide/add/card_key?n=4")
    steps = {squash(s.text()).split(" ", 1)[1]: s for s in root.all(has("data-step"))}
    assert copy.text("page.sql.title") not in steps
    branch_step = steps[copy.text("page.turn.branch.title")]
    assert branch_step.attrs["data-state"] == "done"
    links = [a.attrs["href"] for a in branch_step.all(lambda e: e.tag == "a")]
    assert links == ["/guide/add/branch"]
    cards = steps[copy.text("page.sql_card.step")]
    assert cards.attrs["data-state"] == "current"
    assert copy.text("page.card_incremental.title") not in steps
    # After the cards, the done files step links to its first instance.
    root = guide.get("/guide/add/file_model?n=0")
    steps = {squash(s.text()).split(" ", 1)[1]: s for s in root.all(has("data-step"))}
    cards = steps[copy.text("page.sql_card.step")]
    assert cards.attrs["data-state"] == "done"
    assert [a.attrs["href"] for a in cards.all(lambda e: e.tag == "a")] == ["/guide/add/sql?n=0"]
    root = guide.get("/guide/add/card_key?n=4")
    nexts = [a.attrs["href"] for a in root.all(has("data-link", "next"))]
    # After the last card, the first file page.
    assert nexts == ["/guide/add/file_model?n=0"]
    backs = [
        a.attrs["href"]
        for a in root.all(
            lambda e: e.tag == "a" and e.text().strip() == copy.text("guide.nav.back")
        )
    ]
    assert backs == ["/guide/add/card_other?n=3"]


def test_the_paste_page_shows_its_title_and_no_sentence_of_its_own(guide: Guide) -> None:
    root = guide.get(PASTE)
    (title,) = page_body(root).all(lambda e: e.tag == "h1")
    assert squash(title.text()) == copy.text("page.paste.title")
    marked = ("data-copy", "data-term", "data-project", "data-teach")
    loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
    assert not re.search(r"\w+ \w+ \w+ \w+", loose), loose
    # The paste page has its one action: an empty paste stays on the page.
    response = guide.client.post(PASTE)
    assert response.status_code == 200
    refused = parse(response.get_data(as_text=True))
    assert [squash(e.text()) for e in refused.all(has("data-copy", "page.paste.empty"))] == [
        copy.text("page.paste.empty")
    ]


@pytest.mark.parametrize(
    "raw", ["²", "01", "00", "١", "１", "9" * 5000, "-1", "", "abc", "1 ", "+1"]
)
def test_n_that_is_not_the_canonical_number_is_404(guide: Guide, tmp_path: Path, raw: str) -> None:
    """Only ASCII digits with no leading zero, at most 6 of them, name an instance.

    Any other form is 404, never a 500 and never a second URL for one page.
    """
    _work(guide, tmp_path, CHAINED_INSERTS)
    _stub_templates(guide)
    for url in ("/guide/tour/rule", "/guide/add/sql", "/guide/add/card_key"):
        response = guide.client.get(url, query_string={"n": raw})
        assert response.status_code == 404, (url, raw, response.status_code)
    response = guide.client.post("/guide/add/card_key", query_string={"n": raw})
    assert response.status_code == 404, (raw, response.status_code)


def test_n_in_canonical_form_opens_the_page(guide: Guide, tmp_path: Path) -> None:
    _work(guide, tmp_path, CHAINED_INSERTS)
    _stub_templates(guide)
    for url in ("/guide/tour/rule?n=0", "/guide/tour/rule?n=1", "/guide/add/sql?n=1"):
        assert guide.client.get(url).status_code == 200, url
    # A page that does not repeat has n=0, and no n at all is the same instance.
    assert guide.client.get("/guide/add/area_pick?n=0").status_code == 200
    assert guide.client.get("/guide/add/area_pick").status_code == 200


# ---------------------------------------------------------------- the .yml files of the team


def _tree_group(root: El) -> list[El]:
    """The title of "Your team's project", then each element after it in the side box."""
    (aside,) = root.all(lambda e: e.tag == "aside")
    items = [e for e in aside.children if isinstance(e, El)]
    (title,) = [i for i, e in enumerate(items) if e.all(has("data-copy", "frame.tree.title"))]
    return items[title:]


def test_the_team_tree_says_what_the_yml_files_describe(guide: Guide) -> None:
    """Persona round 7 (Y5, 3 of 5): exposures.yml shows in the side box on
    every page, and no page explains it. One line under the title says what
    the .yml files describe. The tree explains no single file."""
    line = "The .yml files describe the models, the sources and the dashboards of your team."
    assert copy.text("frame.tree.yml") == line
    for url in ("/guide/tour/folders", PASTE):
        root = parse(guide.client.get(url).get_data(as_text=True))
        group = _tree_group(root)
        assert group[0].tag == "h3"
        assert group[1].all(has("data-copy", "frame.tree.yml")), url
        assert squash(group[1].text()) == line
        tree = next(e for e in group if e.attrs.get("class") == "tree")
        names = [squash(e.text()) for e in tree.all(has("data-project", "name"))]
        assert "exposures.yml" in names
        assert not tree.all(has("data-copy"))


def test_the_yml_files_of_the_fixture_describe_what_the_tree_line_says(
    guide_project: Path,
) -> None:
    """The line is true of the team project: its .yml files describe models,
    sources and a dashboard (an exposure of the type dashboard)."""
    found: dict[str, list[dict[str, object]]] = {}
    for path in guide_project.rglob("*.yml"):
        if path.name in ("dbt_project.yml", "profiles.yml") or "target" in path.parts:
            continue
        for key, value in (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).items():
            if isinstance(value, list):
                found.setdefault(key, []).extend(value)
    assert found["models"] and found["sources"]
    assert [e["name"] for e in found["exposures"] if e["type"] == "dashboard"] == [
        "marketing_dashboard"
    ]


def test_the_folders_page_of_a_project_with_no_model_says_so(guide: Guide) -> None:
    """Group 2 walk (issue #98): a project with no model showed an empty
    table and no sentence."""
    state = _state(guide)
    assert state.project_map is not None
    state.project_map = dataclasses.replace(state.project_map, folders=())
    root = page_body(guide.get("/guide/tour/folders"))
    said = [e.attrs["data-copy"] for e in root.all(has("data-copy"))]
    assert "page.tour.folders.none" in said
    assert "page.tour.folders.lead" not in said
    assert not root.all(has("class", "card"))
