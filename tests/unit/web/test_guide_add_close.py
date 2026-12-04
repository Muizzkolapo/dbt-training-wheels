"""Add page 3: your team has a model that is close (spec 16.2 page 3, 6.8.3).

The page shows only when a team model already has a measure of the new model
(`dbtw.core.exists`). It shows that model, its file and the measure, and
teaches "grain". Its one action is "Build a new model" (plan S4c, recorded
deviation 1: "Change it instead" comes with the change job). The pull
request summary names the close model (`add.summary.close`).

Each test drives the Flask app over a copy of `guide_shop` with one more team
model, `revenue`, that sums `amount` from `stg_shop__orders`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.contexts import edited_map
from tests.fake_dbt import FakeDbt
from tests.unit.web.test_guide_add_files import _answer_the_rest
from tests.unit.web.test_guide_add_start import (
    AREA,
    BRANCH,
    DECLARED,
    PASTE,
    WEEKLY,
    _pick,
    _post,
    _texts,
    _work,
    assert_action_done,
    assert_waits_for_action,
)
from tests.unit.web.test_guide_add_turn import _build, _summary, _write_all
from tests.unit.web.test_guide_routes import (
    TERMS,
    El,
    Guide,
    _add_origin,
    _guide,
    has,
    page_body,
    parse,
    squash,
)

from dbtw.core import copy
from dbtw.core.exists import ExistingMeasure
from dbtw.core.guide import check_instances
from dbtw.core.teach import GUIDE_TERMS, terms_in
from dbtw.web.guide_add import instances

CLOSE = "/guide/add/close"
REVENUE = "models/marts/marketing/revenue.sql"


def _with_revenue(project: Path, fake_dbt: FakeDbt) -> Path:
    """Add the team model `revenue` to `project`, and return the map of the project.

    The map holds the `raw_code` of each model, as `dbt parse` writes it: the
    close check reads that code.
    """
    (project / REVENUE).write_text(
        "select sum(amount) as revenue from {{ ref('stg_shop__orders') }}\n", encoding="utf-8"
    )
    declared = "models/staging/shop/_shop__sources.yml"
    made = edited_map(
        project,
        "guide_shop",
        models={
            "models/staging/shop/stg_shop__orders.sql": None,
            "models/staging/shop/stg_shop__customers.sql": None,
            "models/marts/marketing/fct_orders.sql": "table",
            "models/marts/marketing/dim_customers.sql": "table",
            REVENUE: "table",
        },
        sources=[(declared, "shop", "orders"), (declared, "shop", "customers")],
        reads={
            "stg_shop__orders": ["shop.orders"],
            "stg_shop__customers": ["shop.customers"],
            "fct_orders": ["stg_shop__orders"],
            "dim_customers": ["stg_shop__customers"],
            "revenue": ["stg_shop__orders"],
        },
    )
    manifest = json.loads(made.read_text(encoding="utf-8"))
    for node in manifest["nodes"].values():
        path = node.get("original_file_path", "")
        if node.get("resource_type") == "model" and (project / path).is_file():
            node["raw_code"] = (project / path).read_text(encoding="utf-8")
    made.write_text(json.dumps(manifest), encoding="utf-8")
    fake_dbt.maps[project] = made
    return made


@pytest.fixture
def guide(guide_project: Path, tmp_path: Path, fake_dbt: FakeDbt) -> Guide:
    made = _guide(guide_project, _with_revenue(guide_project, fake_dbt), tmp_path)
    _add_origin(made)
    made.ready()
    return made


def _to_close(guide: Guide) -> None:
    guide.get(PASTE)
    assert _post(guide, PASTE, {"sql": WEEKLY, "name": "weekly"}) == AREA
    assert _pick(guide, "models/marts/marketing") == CLOSE


def _forms(root: El) -> list[El]:
    return page_body(root).all(lambda e: e.tag == "form")


def _project(root: El) -> list[str]:
    return [squash(e.text()) for e in page_body(root).all(has("data-project"))]


def test_area_goes_to_the_close_page_that_names_the_team_model(guide: Guide) -> None:
    _to_close(guide)
    assert _work(guide).close == ExistingMeasure("revenue", REVENUE, "sum(amount)")
    response = guide.client.get(CLOSE)
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert _texts(root, "page.close.lead") == [
        copy.text("page.close.lead", model="revenue", path=REVENUE, measure="sum(amount)")
    ]
    assert _texts(root, "page.close.grain") == [copy.text("page.close.grain", model="revenue")]
    assert {"revenue", REVENUE, "sum(amount)"} <= set(_project(root))
    assert [e.attrs["data-for"] for e in root.all(has("data-teach", "full"))] == ["grain"]
    (form,) = _forms(root)
    assert form.attrs["action"] == CLOSE
    assert squash(form.text()) == copy.text("page.close.action")


def test_the_close_page_has_one_primary_button_until_its_action(guide: Guide) -> None:
    _to_close(guide)
    assert_waits_for_action(guide.get(CLOSE), "page.close.action", "page.close.next_locked")
    _post(guide, CLOSE, {})
    assert_action_done(guide.get(CLOSE), "page.close.next_locked")


def test_the_step_total_shows_after_the_close_action(guide: Guide) -> None:
    """A new area pick can take the close page away: no step total before its action."""
    _to_close(guide)
    root = guide.get(CLOSE)
    assert _texts(root, "guide.step.number") == [copy.text("guide.step.number", number="3")]
    assert _texts(root, "guide.step.position") == []
    _post(guide, CLOSE, {})
    root = guide.get(CLOSE)
    steps = str(len(root.all(has("data-step"))))
    assert _texts(root, "guide.step.position") == [
        copy.text("guide.step.position", number="3", total=steps)
    ]


def test_the_branch_page_waits_for_the_close_action(guide: Guide) -> None:
    _to_close(guide)
    response = guide.client.get(BRANCH)
    assert response.status_code == 303
    assert response.headers["Location"] == CLOSE

    assert _post(guide, CLOSE, {}) == BRANCH
    assert _work(guide).close_seen is True
    assert guide.client.get(BRANCH).status_code == 200
    # Back on the close page: what the person chose, and no second action.
    root = guide.get(CLOSE)
    assert _texts(root, "page.close.chosen") == [copy.text("page.close.chosen", model="revenue")]
    assert _forms(root) == []


def test_the_job_goes_through_the_close_page_to_the_summary(guide: Guide) -> None:
    """Into the close page and out of it: the branch, the files, the build and
    the summary, which names the close model."""
    _to_close(guide)
    assert _post(guide, CLOSE, {}) == BRANCH
    assert _post(guide, BRANCH, {}) == "/guide/add/sql?n=0"
    session = _work(guide).session
    assert session is not None
    _answer_the_rest(session)
    _write_all(guide)
    _build(guide)
    lines = _summary(guide)
    assert lines[-1] == copy.text("add.summary.close", model="revenue", measure="sum(amount)")
    assert copy.text("add.summary.model", model="weekly", folder="models/marts/marketing") in lines


def test_a_new_area_pick_asks_the_close_page_again(guide: Guide) -> None:
    _to_close(guide)
    _post(guide, CLOSE, {})
    assert _pick(guide, "models/marts/marketing") == CLOSE
    assert _work(guide).close_seen is False
    assert guide.client.get(BRANCH).headers["Location"] == CLOSE


def test_the_close_page_names_the_folder_the_tool_uses_with_no_area(guide: Guide) -> None:
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": WEEKLY, "name": "weekly"})
    assert _pick(guide, "unknown") == CLOSE
    root = guide.get(CLOSE)
    assert _texts(root, "page.area_pick.tool_picks") == [
        copy.text("page.area_pick.tool_picks", folder="models/marts/marketing")
    ]


def test_the_pages_with_a_close_model_keep_the_one_page_rule(guide: Guide) -> None:
    _to_close(guide)
    shown = [page for page, _n in instances(_work(guide))]
    assert [page.key for page in shown[:4]] == ["paste", "area_pick", "close", "branch"]
    assert check_instances(shown) == ()


def test_close_page_says_only_copy_and_declared_terms(guide: Guide) -> None:
    """Every sentence is copy, a term or project data (spec 16.1.4), before and after the action."""
    _to_close(guide)
    pages = [guide.get(CLOSE)]
    _post(guide, CLOSE, {})
    pages.append(guide.get(CLOSE))
    marked = ("data-copy", "data-term", "data-project", "data-teach", "data-engine")
    skipped = ("data-teach", "data-project", "data-engine")
    page = DECLARED["close"]
    allowed = set(page.uses) | {page.teaches}
    for root in pages:
        for element in root.all(has("data-copy")):
            name = element.attrs["data-copy"]
            assert copy.pattern(name).fullmatch(squash(element.text())), name
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not any(c.isalpha() for c in loose), loose
        said = squash(
            page_body(root).text(
                lambda e: any(m in e.attrs for m in skipped) or e.attrs.get("class") == "kicker"
            )
        )
        assert {t.name for t in terms_in(said, GUIDE_TERMS)} <= allowed
        for element in root.all(has("data-term")):
            assert element.attrs["data-term"] in TERMS
