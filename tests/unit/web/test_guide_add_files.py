"""Review one file, write one file: the file pages of the add job.

Spec 16.2 "Add a new model" page 7, 6.4.4 and 16.3.1. One page for each file
that the change writes. The page shows the diff of the file on disk against
the new text, and its one action "Write this file" writes only that file,
on a work branch, and only when the file on disk is as the page showed it.

Each test drives the Flask app over a copy of the `guide_shop` project, with
git for real against a bare `origin`, as `test_guide_add_start` does. The
cards are answered through the session, because the card pages are a page
of their own task.
"""

from __future__ import annotations

import json

import pytest
import yaml
from tests.contexts import edited_map
from tests.unit.web.test_guide_add_start import (
    _engine,
    _out,
    _paste,
    _pick_if_offered,
    _post,
    _state,
    _texts,
    _work,
    next_link,
    primaries,
)
from tests.unit.web.test_guide_add_start import guide as guide  # noqa: F401  (fixture)
from tests.unit.web.test_guide_routes import (
    TERMS,
    El,
    Guide,
    _git,
    has,
    page_body,
    parse,
    squash,
)

from dbtw.core import copy
from dbtw.core.assemble.cards import cards_by_model
from dbtw.core.guide import ADD_PAGES
from dbtw.core.projectmap import load_map
from dbtw.core.teach import GUIDE_TERMS, terms_in
from dbtw.web import guide_files
from dbtw.web.guide_add import add_job, instances
from dbtw.web.state import Session

BRANCH = "/guide/add/branch"
DECLARED = {page.key: page for page in ADD_PAGES}
# Reads a raw table that has a clean copy (orders) and one that has none
# (payments): accepted, the clean copy gives a staging model, its .yml and a
# sources .yml. The order is the order of the writes, and each write leaves a
# project that dbt can parse: the sources .yml first, then each model after
# the models that it reads, each with its .yml.
CLEAN = (
    "SELECT o.customer_id, sum(p.amount) AS total FROM shop.orders o\n"
    "JOIN shop.payments p ON p.order_id = o.id GROUP BY o.customer_id\n"
)
CLEAN_FILES = [
    ("file_sources", "models/staging/shop/sources.yml"),
    ("file_model", "models/staging/shop/stg_shop__payments.sql"),
    ("file_schema", "models/staging/shop/stg_shop__payments.yml"),
    ("file_model", "models/marts/marketing/weekly.sql"),
    ("file_schema", "models/marts/marketing/weekly.yml"),
]
# A list of values in the SQL: accepted, it is a seed (a .csv and its .yml).
SEED = (
    "WITH status_names(code, label) AS (VALUES (1, 'Placed'), (2, 'Shipped'))\n"
    "SELECT o.id, MAX(s.label) AS label FROM shop.orders AS o\n"
    "LEFT JOIN status_names AS s ON s.code = o.status GROUP BY o.id\n"
)
SEED_FILES = [
    ("file_seed", "seeds/weekly_status_names.csv"),
    ("file_seed", "seeds/weekly_status_names.yml"),
    ("file_model", "models/marts/marketing/weekly.sql"),
    ("file_schema", "models/marts/marketing/weekly.yml"),
]
# Reads a team model and nothing reads it: an end model in models/marts/marketing.
COUNTS = "SELECT customer_id, count(*) AS n FROM stg_shop__orders GROUP BY customer_id"
# A key of two columns, and no dbt_utils: a key test file under tests/.
TWO_KEYS = "SELECT a_code, b_code, count(*) AS n FROM shop.orders GROUP BY a_code, b_code\n"


def _start(guide: Guide, sql: str, answers: dict[str, str]) -> None:
    """Paste `sql`, pick the area, start the branch, then give each answer."""
    _paste(guide, sql, "weekly")
    _pick_if_offered(guide, "models/marts/marketing")
    _post(guide, BRANCH, {})
    session = _work(guide).session
    assert session is not None
    for key, answer in answers.items():
        session.answer(key, answer)
    _answer_the_rest(session)


def _answer_the_rest(session: Session) -> None:
    """Answer each open card with the answer that the tool proposes.

    A file page after the first card with no answer does not open
    (`guide_cards.first_open`). An answer can add cards, so repeat.
    """
    for _round in range(10):
        open_cards = [
            decision
            for _model, group in cards_by_model(session.current())
            for decision in group
            if decision.key not in session.answers
        ]
        if not open_cards:
            return
        for decision in open_cards:
            chosen = next(o for o in decision.options if o.label == decision.chosen)
            session.answer(decision.key, chosen.answer_id)
    raise AssertionError("the cards did not settle in 10 rounds")


def _clean(guide: Guide) -> None:
    _start(
        guide,
        CLEAN,
        {
            "assemble.clean_copy.weekly.shop.payments": "accept",
            "assemble.key.weekly": "key_yes:customer_id",
        },
    )


def _seed(guide: Guide) -> None:
    _start(
        guide,
        SEED,
        {"assemble.seed.weekly.status_names": "accept", "assemble.key.weekly": "key_yes:id"},
    )


def _url(key: str, n: int) -> str:
    return f"/guide/add/{key}?n={n}"


def _files(guide: Guide) -> list[tuple[str, int]]:
    return [(page.key, n) for page, n in instances(_work(guide)) if page.repeat == "file"]


def _diff(root: El) -> list[str]:
    return [e.text() for e in page_body(root).all(has("data-project", "diff"))]


def _forms(root: El) -> list[El]:
    return page_body(root).all(lambda e: e.tag == "form")


def _write_first(guide: Guide, files: list[tuple[str, str]], count: int) -> None:
    """Review and write the first `count` files, in page order."""
    for n, (key, _path) in enumerate(files[:count]):
        guide.get(_url(key, n))
        _post(guide, _url(key, n), {})


def _new_text(guide: Guide, n: int) -> str:
    work = _work(guide)
    return guide_files.preview_files(work)[n].content


def _declare_payments(guide: Guide) -> None:
    """Give the guide a new map, in which the project declares shop.payments."""
    state = _state(guide)
    declared = "models/staging/shop/_shop__sources.yml"
    state.project_map = load_map(
        guide.project,
        edited_map(
            guide.project,
            "guide_shop",
            models={
                "models/staging/shop/stg_shop__orders.sql": None,
                "models/staging/shop/stg_shop__customers.sql": None,
                "models/marts/marketing/fct_orders.sql": "table",
                "models/marts/marketing/dim_customers.sql": "table",
            },
            sources=[
                (declared, "shop", "orders"),
                (declared, "shop", "customers"),
                (declared, "shop", "payments"),
            ],
            reads={
                "stg_shop__orders": ["shop.orders"],
                "stg_shop__customers": ["shop.customers"],
                "fct_orders": ["stg_shop__orders"],
                "dim_customers": ["stg_shop__customers"],
            },
        ),
    )


# ---------------------------------------------------------------- the pages


def test_one_page_for_each_file_in_the_set(guide: Guide) -> None:
    _clean(guide)
    work = _work(guide)
    shown = guide_files.preview_files(work)
    assert [(f"file_{f.kind}", f.path) for f in shown] == CLEAN_FILES
    assert _files(guide) == [(key, n) for n, (key, _path) in enumerate(CLEAN_FILES)]
    for n, (key, path) in enumerate(CLEAN_FILES):
        root = guide.get(_url(key, n))
        assert _texts(root, "page.file.path") == [copy.text("page.file.path", path=path)]
        # A new file: every line is added, and the added lines are the new text.
        lines = _diff(root)
        added = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
        assert added == shown[n].content.splitlines(), path
        assert not [line for line in lines if line.startswith("-") and not line.startswith("---")]
        (form,) = _forms(root)
        assert form.attrs["action"] == f"/guide/add/{key}?n={n}"
        assert squash(form.text()) == copy.text("page.file.action")
    # The model file holds the model's SQL; the sources file names payments.
    assert "shop" in shown[0].content and "payments" in shown[0].content
    # Nothing is written by a review.
    assert not (guide.project / CLEAN_FILES[0][1]).exists()


def _lead(root: El) -> tuple[str, str]:
    (lead,) = [e for e in page_body(root).all(has("data-copy")) if ".lead" in e.attrs["data-copy"]]
    return lead.attrs["data-copy"], squash(lead.text())


def test_the_lead_of_a_yml_file_page_names_only_what_the_file_holds(guide: Guide) -> None:
    """Persona round 4, U12: the lead said "and its data tests" over a .yml
    file that holds no test. The clean copy's .yml holds its description
    only. The end model's .yml holds its description and the tests of its
    key (`customer_id`: one column, so `unique` and `not_null`)."""
    _clean(guide)
    clean_copy = yaml.safe_load(_new_text(guide, 2))["models"][0]
    end = yaml.safe_load(_new_text(guide, 4))["models"][0]
    assert "description" in clean_copy and "columns" not in clean_copy
    assert "data_tests" not in clean_copy
    # guide_shop writes data_tests: in its .yml files, so the new file does too (issue #78).
    assert "description" in end and end["columns"][0]["data_tests"] == ["unique", "not_null"]

    key, said = _lead(guide.get(_url("file_schema", 2)))
    assert (key, said) == ("page.file_schema.lead", copy.text("page.file_schema.lead"))
    assert "test" not in said, said
    assert "description of the model" in said, said
    key, said = _lead(guide.get(_url("file_schema", 4)))
    assert (key, said) == ("page.file_schema.lead.tests", copy.text("page.file_schema.lead.tests"))
    assert "description of the model" in said and "data tests" in said, said


def _taught(root: El) -> list[tuple[str, str]]:
    return [(e.attrs["data-teach"], e.attrs["data-for"]) for e in root.all(has("data-teach"))]


def test_a_yml_file_page_with_no_test_teaches_and_reminds_no_data_test(guide: Guide) -> None:
    """Persona round 5, V5: the .yml page of the clean copy holds no test, and
    its term list still reminded the person of "data test". The .yml page of
    the end model holds the key tests: it teaches the term."""
    _clean(guide)
    for n in (0, 1):
        guide.get(_url(("file_sources", "file_model")[n], n))
        _post(guide, _url(("file_sources", "file_model")[n], n), {})
    root = guide.get(_url("file_schema", 2))
    assert _taught(root) == []
    assert root.all(has("data-term", "data test")) == []
    _post(guide, _url("file_schema", 2), {})
    guide.get(_url("file_model", 3))
    _post(guide, _url("file_model", 3), {})
    root = guide.get(_url("file_schema", 4))
    assert _taught(root) == [("full", "data test")]


def test_the_lead_of_a_yml_file_with_no_description_says_that_it_names_the_model() -> None:
    """A .yml entry can hold the model name only, or the name and the tests
    (`render_schema_yaml(always=True)`)."""
    name_only = guide_files.PreviewFile(
        "models/x.yml", "schema", "version: 2\nmodels:\n  - name: x\n"
    )
    tested = guide_files.PreviewFile(
        "models/x.yml",
        "schema",
        "version: 2\nmodels:\n  - name: x\n    tests:\n"
        "      - dbt_utils.unique_combination_of_columns:\n"
        "          combination_of_columns: [a, b]\n",
    )
    assert guide_files.lead_key(name_only) == "page.file_schema.lead.name"
    assert guide_files.lead_key(tested) == "page.file_schema.lead.name_tests"
    for key in ("page.file_schema.lead.name", "page.file_schema.lead.name_tests"):
        assert "description" not in copy.text(key), key
    assert "data tests" in copy.text("page.file_schema.lead.name_tests")
    assert "test" not in copy.text("page.file_schema.lead.name")


def test_a_file_page_out_of_range_or_of_another_kind_is_404(guide: Guide) -> None:
    _clean(guide)
    guide.get(_url("file_model", 5), status=404)
    guide.get(_url("file_schema", 0), status=404)
    guide.get(_url("file_seed", 0), status=404)


def test_the_diff_of_a_file_on_disk_shows_the_removed_and_added_lines(guide: Guide) -> None:
    _clean(guide)
    path = guide.project / CLEAN_FILES[3][1]
    path.write_text("select 1 as old_line\n", encoding="utf-8")
    lines = _diff(guide.get(_url("file_model", 3)))
    assert "-select 1 as old_line" in lines
    added = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
    assert added == _new_text(guide, 3).splitlines()


# ---------------------------------------------------------------- the write


def test_write_this_file_writes_only_that_file(guide: Guide) -> None:
    _clean(guide)
    start = _out(guide.project, "rev-parse", "HEAD")
    guide.get(_url("file_sources", 0))
    assert _post(guide, "/guide/add/file_sources?n=0", {}) == _url("file_model", 1)
    first = guide.project / CLEAN_FILES[0][1]
    assert first.read_text(encoding="utf-8") == _new_text(guide, 0)
    for _key, path in CLEAN_FILES[1:]:
        assert not (guide.project / path).exists(), path
    status = _out(guide.project, "status", "--porcelain", "-uall")
    assert status.splitlines() == [f"?? {CLEAN_FILES[0][1]}"]
    assert _work(guide).written == [CLEAN_FILES[0][1]]
    # The tool commits nothing.
    assert _out(guide.project, "rev-parse", "HEAD") == start
    # Back on the page: the file is written, the diff is empty, no action.
    root = guide.get(_url("file_sources", 0))
    assert _texts(root, "page.file.written") == [copy.text("page.file.written")]
    assert _diff(root) == []
    assert _forms(root) == []


def test_a_file_page_has_one_primary_button(guide: Guide) -> None:
    """Before the write, "Write this file" is the one primary button. Next stays
    a link (the person can read the next file first), but it is not primary.
    After the write, Next is the one primary button."""
    _clean(guide)
    url = _url("file_sources", 0)
    root = guide.get(url)
    assert primaries(root) == [copy.text("page.file.action")]
    link = next_link(root)
    assert link.attrs["href"] == _url("file_model", 1)
    assert "primary" not in link.attrs["class"].split()
    _post(guide, url, {})
    root = guide.get(url)
    assert primaries(root) == [copy.text("guide.nav.next")]


def test_hand_edit_after_review_refuses_and_shows_again(guide: Guide) -> None:
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 3)
    rel = CLEAN_FILES[3][1]
    target = guide.project / rel
    guide.get(_url("file_model", 3))
    # The person makes the file by hand after the review.
    target.write_text("select 2 as by_hand\n", encoding="utf-8")
    root = parse(_post(guide, "/guide/add/file_model?n=3", {}, status=200))
    assert _texts(root, "git.fail.changed_after_review") == [
        copy.text("git.fail.changed_after_review", file=rel)
    ]
    assert target.read_text(encoding="utf-8") == "select 2 as by_hand\n"
    assert _work(guide).written == [path for _key, path in CLEAN_FILES[:3]]
    # The page shows the new diff: the hand-made line goes away.
    assert "-select 2 as by_hand" in _diff(root)
    (form,) = _forms(root)
    # The page recorded what it showed. A second click passes the digest rule,
    # but the add job adds new files only: the hand-made file stays.
    root = parse(_post(guide, "/guide/add/file_model?n=3", {}, status=200))
    assert _texts(root, "page.file.exists") == [copy.text("page.file.exists", path=rel)]
    assert target.read_text(encoding="utf-8") == "select 2 as by_hand\n"
    assert _work(guide).written == [path for _key, path in CLEAN_FILES[:3]]


def test_write_on_the_default_branch_is_refused(guide: Guide) -> None:
    _clean(guide)
    _out(guide.project, "switch", "-q", "main")
    guide.get(_url("file_sources", 0))
    root = parse(_post(guide, "/guide/add/file_sources?n=0", {}, status=200))
    assert _texts(root, "git.fail.on_default") == [copy.text("git.fail.on_default", default="main")]
    assert not (guide.project / CLEAN_FILES[0][1]).exists()
    assert _work(guide).written == []


def test_write_with_no_review_asks_for_the_review_first(guide: Guide) -> None:
    _clean(guide)
    root = parse(_post(guide, "/guide/add/file_sources?n=0", {}, status=200))
    assert _texts(root, "page.file.review_first") == [copy.text("page.file.review_first")]
    assert not (guide.project / CLEAN_FILES[0][1]).exists()
    # That page showed the diff, so now the write goes.
    assert _post(guide, "/guide/add/file_sources?n=0", {}) == _url("file_model", 1)
    assert (guide.project / CLEAN_FILES[0][1]).is_file()


def test_write_of_a_text_that_changed_after_the_review_asks_for_the_review_again(
    guide: Guide,
) -> None:
    """The review was of other text: an answer changed the file after the page showed it."""
    _start(guide, CLEAN, {"assemble.clean_copy.weekly.shop.payments": "accept"})
    guide.get(_url("file_model", 3))
    seen = _new_text(guide, 3)
    session = _work(guide).session
    assert session is not None
    session.answer("assemble.clean_copy.weekly.shop.payments", "decline")
    # As the card page does after each answer.
    session.drop_stale_answers()
    files = guide_files.preview_files(_work(guide))
    assert [f.path for f in files] == [
        "models/staging/shop/sources.yml",
        "models/marts/marketing/weekly.sql",
        # The purpose from the area page is the description of weekly.
        "models/marts/marketing/weekly.yml",
    ]
    assert files[1].content != seen
    root = parse(_post(guide, "/guide/add/file_model?n=1", {}, status=200))
    assert _texts(root, "page.file.review_first") == [copy.text("page.file.review_first")]
    assert not (guide.project / files[1].path).exists()


def test_existing_seed_path_refuses_before_any_write(guide: Guide) -> None:
    _seed(guide)
    assert [(f"file_{f.kind}", f.path) for f in guide_files.preview_files(_work(guide))] == (
        SEED_FILES
    )
    theirs = guide.project / "seeds" / "weekly_status_names.csv"
    theirs.write_text("code,label\n9,Theirs\n", encoding="utf-8")
    guide.get(_url("file_seed", 0))
    root = parse(_post(guide, "/guide/add/file_seed?n=0", {}, status=200))
    (reason,) = _engine(root)
    assert "already has seeds/weekly_status_names.csv" in reason
    assert "This tool wrote nothing" in reason
    for _key, path in SEED_FILES[1:]:
        assert not (guide.project / path).exists(), path
    assert theirs.read_text(encoding="utf-8") == "code,label\n9,Theirs\n"
    assert _work(guide).written == []


def test_existing_key_test_path_refuses_before_any_write(guide: Guide) -> None:
    _start(guide, TWO_KEYS, {"assemble.key.weekly": "key_yes:a_code,b_code"})
    files = guide_files.preview_files(_work(guide))
    assert [(f.kind, f.path) for f in files] == [
        ("model", "models/marts/marketing/weekly.sql"),
        # The .yml holds the grain that the Yes confirmed (a description).
        ("schema", "models/marts/marketing/weekly.yml"),
        ("key_test", "tests/weekly_key_is_unique.sql"),
    ]
    theirs = guide.project / "tests" / "weekly_key_is_unique.sql"
    theirs.parent.mkdir()
    theirs.write_text("select 1 where false\n", encoding="utf-8")
    guide.get(_url("file_model", 0))
    root = parse(_post(guide, "/guide/add/file_model?n=0", {}, status=200))
    (reason,) = _engine(root)
    assert "already has the file tests/weekly_key_is_unique.sql" in reason
    assert not (guide.project / files[0].path).exists()
    assert _work(guide).written == []


def test_the_set_check_runs_only_before_the_first_write(guide: Guide) -> None:
    """After the seed .csv is written, the next file of the seed is not refused for it."""
    _seed(guide)
    for n, (key, path) in enumerate(SEED_FILES):
        guide.get(_url(key, n))
        _post(guide, f"/guide/add/{key}?n={n}", {})
        assert (guide.project / path).is_file(), path
    assert _work(guide).written == [path for _key, path in SEED_FILES]


def test_build_select_lists_the_written_models_and_seeds(guide: Guide) -> None:
    _seed(guide)
    work = _work(guide)
    assert add_job(work).build_select == ()
    _write_first(guide, SEED_FILES, 1)
    assert add_job(work).build_select == ("weekly_status_names",)
    # A .yml file alone selects nothing.
    guide.get(_url("file_seed", 1))
    _post(guide, _url("file_seed", 1), {})
    assert add_job(work).build_select == ("weekly_status_names",)
    guide.get(_url("file_model", 2))
    _post(guide, _url("file_model", 2), {})
    assert add_job(work).build_select == ("weekly_status_names", "weekly")


# ---------------------------------------------------------------- the preview


def test_the_preview_is_made_once_for_each_page_load(
    guide: Guide, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean(guide)
    made: list[int] = []
    real = guide_files.emit

    def counted(*args: object, **kwargs: object) -> object:
        made.append(1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(guide_files, "emit", counted)
    root = guide.get(_url("file_sources", 0))
    assert _texts(root, "page.file.path") == [copy.text("page.file.path", path=CLEAN_FILES[0][1])]
    assert len(made) == 1
    # The same page again: the work keeps the preview, nothing changed.
    made.clear()
    guide.get(_url("file_sources", 0))
    assert made == []
    # The build page asks for the page list, the page lock and the add job's
    # selection: still one preview. It opens after every file is written.
    monkeypatch.setattr(guide_files, "emit", real)
    _write_first(guide, CLEAN_FILES, len(CLEAN_FILES))
    monkeypatch.setattr(guide_files, "emit", counted)
    made.clear()
    _work(guide).previews = None
    guide.get("/guide/add/build")
    assert len(made) == 1


def test_the_preview_follows_a_change_of_answers_and_of_the_project_map(guide: Guide) -> None:
    _clean(guide)
    work = _work(guide)
    before = guide_files.preview_files(work)
    assert len(before) == 5
    session = work.session
    assert session is not None
    session.answer("assemble.clean_copy.weekly.shop.payments", "decline")
    # As the card page does after each answer.
    session.drop_stale_answers()
    after = guide_files.preview_files(work)
    assert [f.path for f in after] == [
        "models/staging/shop/sources.yml",
        "models/marts/marketing/weekly.sql",
        "models/marts/marketing/weekly.yml",
    ]
    # A new map with a declared payments table: no sources file now.
    _declare_payments(guide)
    assert [f.path for f in guide_files.preview_files(work)] == [
        "models/marts/marketing/weekly.sql",
        "models/marts/marketing/weekly.yml",
    ]


# ---------------------------------------------------------------- the words


def test_file_pages_say_only_copy_and_declared_terms(guide: Guide) -> None:
    """Every sentence is copy, a term, project data or engine prose (spec 16.1.4).

    Each kind of file page, before and after its action, and with a refusal.
    """
    marked = ("data-copy", "data-term", "data-project", "data-teach", "data-engine")
    skipped = ("data-teach", "data-project", "data-engine")
    pages: list[tuple[str, El]] = []
    _seed(guide)
    for n, (key, _path) in enumerate(SEED_FILES):
        pages.append((key, guide.get(_url(key, n))))
    _write_first(guide, SEED_FILES, 2)
    (guide.project / SEED_FILES[2][1]).write_text("select 3\n", encoding="utf-8")
    pages.append(("file_model", parse(_post(guide, "/guide/add/file_model?n=2", {}, 200))))
    # The second click: the add job does not write over the hand-made file.
    pages.append(("file_model", parse(_post(guide, "/guide/add/file_model?n=2", {}, 200))))
    (guide.project / SEED_FILES[2][1]).unlink()
    guide.get(_url("file_model", 2))
    _post(guide, "/guide/add/file_model?n=2", {})
    pages.append(("file_model", guide.get(_url("file_model", 2))))
    _paste(guide, CLEAN, "weekly")
    _pick_if_offered(guide, "models/marts/marketing")
    _post(guide, BRANCH, {})
    session = _work(guide).session
    assert session is not None
    session.answer("assemble.clean_copy.weekly.shop.payments", "accept")
    _answer_the_rest(session)
    pages.append(("file_sources", guide.get(_url("file_sources", 0))))
    _start(guide, TWO_KEYS, {"assemble.key.weekly": "key_yes:a_code,b_code"})
    pages.append(("file_key_test", guide.get(_url("file_key_test", 2))))
    assert {key for key, _ in pages} >= {
        "file_model",
        "file_schema",
        "file_sources",
        "file_seed",
        "file_key_test",
    }
    for key, root in pages:
        page = DECLARED[key]
        for element in root.all(has("data-copy")):
            name = element.attrs["data-copy"]
            assert copy.pattern(name).fullmatch(squash(element.text())), (key, name)
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not any(c.isalpha() for c in loose), (key, loose)
        said = squash(
            page_body(root).text(
                lambda e: any(m in e.attrs for m in skipped) or e.attrs.get("class") == "kicker"
            )
        )
        used = {t.name for t in terms_in(said, GUIDE_TERMS)}
        allowed = set(page.uses) | ({page.teaches} if page.teaches else set())
        assert used <= allowed, (key, used - allowed)
        for element in root.all(has("data-term")):
            assert element.attrs["data-term"] in TERMS
        # What the file is for: one lead line on each file page (spec 16.2 page 7).
        leads = [e for e in root.all(has("data-copy")) if ".lead" in e.attrs["data-copy"]]
        assert len(leads) == 1, key


# ---------------------------------------------------------------- write order


def test_a_file_write_waits_for_the_earlier_files(guide: Guide) -> None:
    """A model written before the files that it reads would break `dbt parse`."""
    _clean(guide)
    guide.get(_url("file_model", 1))
    root = parse(_post(guide, _url("file_model", 1), {}, status=200))
    assert _texts(root, "page.file.earlier_first") == [
        copy.text("page.file.earlier_first", path=CLEAN_FILES[0][1])
    ]
    assert not (guide.project / CLEAN_FILES[1][1]).exists()


def test_the_work_reads_the_project_as_it_was_before_the_first_write(guide: Guide) -> None:
    """After a write the guide parses again, and the new map holds the tool's
    own files. The conversion must not change because of them."""
    _clean(guide)
    before = guide_files.preview_files(_work(guide))
    guide.get(_url("file_sources", 0))
    _post(guide, _url("file_sources", 0), {})
    state = _state(guide)
    other = load_map(guide.project, edited_map(guide.project, "guide_shop", models={}))
    state.project_map = other
    work = _work(guide)
    work.previews = None
    assert guide_files.preview_files(work) == before


def test_a_refused_first_write_does_not_freeze_the_project(guide: Guide) -> None:
    """The first write is refused (default branch): the work still reads the project."""
    _clean(guide)
    _out(guide.project, "switch", "-q", "main")
    guide.get(_url("file_sources", 0))
    root = parse(_post(guide, "/guide/add/file_sources?n=0", {}, status=200))
    assert _texts(root, "git.fail.on_default") == [copy.text("git.fail.on_default", default="main")]
    # The project now declares shop.payments: the sources .yml goes away.
    _declare_payments(guide)
    assert [f.path for f in guide_files.preview_files(_work(guide))] == [
        path for _key, path in CLEAN_FILES[1:]
    ]


# ---------------------------------------------------------------- written by hand


def test_a_written_file_deleted_by_hand_stops_the_later_writes(guide: Guide) -> None:
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    first = guide.project / CLEAN_FILES[0][1]
    first.unlink()
    guide.get(_url("file_model", 1))
    root = parse(_post(guide, _url("file_model", 1), {}, status=200))
    assert _texts(root, "page.file.earlier_first") == [
        copy.text("page.file.earlier_first", path=CLEAN_FILES[0][1])
    ]
    assert not (guide.project / CLEAN_FILES[1][1]).exists()


# A change by hand to a file that the tool wrote: a comment at the end.
HAND = "# My note on this file.\n"


def _change_by_hand(guide: Guide, n: int) -> str:
    """Add `HAND` to written file `n`. Returns the new text on disk."""
    path = guide.project / guide_files.preview_files(_work(guide))[n].path
    text = path.read_text(encoding="utf-8") + HAND
    path.write_text(text, encoding="utf-8")
    return text


def test_a_written_file_changed_by_hand_lets_the_later_writes_go_on(guide: Guide) -> None:
    """A file that the tool wrote and the person changed is "changed by you":
    it counts as written, so the next file writes."""
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    _change_by_hand(guide, 0)
    guide.get(_url("file_model", 1))
    assert _post(guide, _url("file_model", 1), {}) == _url("file_schema", 2)
    assert (guide.project / CLEAN_FILES[1][1]).read_text(encoding="utf-8") == _new_text(guide, 1)
    assert _work(guide).written == [CLEAN_FILES[0][1], CLEAN_FILES[1][1]]


def test_the_page_of_a_written_file_deleted_by_hand_offers_the_write_again(guide: Guide) -> None:
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    first = guide.project / CLEAN_FILES[0][1]
    first.unlink()
    root = guide.get(_url("file_sources", 0))
    assert _texts(root, "page.file.written") == []
    lines = _diff(root)
    added = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
    assert added == _new_text(guide, 0).splitlines()
    (form,) = _forms(root)
    assert form.attrs["action"] == _url("file_sources", 0)
    assert _post(guide, _url("file_sources", 0), {}) == _url("file_model", 1)
    assert first.read_text(encoding="utf-8") == _new_text(guide, 0)
    assert _work(guide).written == [CLEAN_FILES[0][1]]


@pytest.mark.parametrize("changed", [0, 2], ids=["seed_csv", "model_sql"])
def test_build_select_keeps_a_written_file_changed_by_hand(guide: Guide, changed: int) -> None:
    _seed(guide)
    _write_first(guide, SEED_FILES, 4)
    work = _work(guide)
    _change_by_hand(guide, changed)
    assert add_job(work).build_select == ("weekly_status_names", "weekly")


def test_build_select_leaves_out_a_written_file_deleted_by_hand(guide: Guide) -> None:
    _seed(guide)
    _write_first(guide, SEED_FILES, 3)
    work = _work(guide)
    assert add_job(work).build_select == ("weekly_status_names", "weekly")
    (guide.project / SEED_FILES[0][1]).unlink()
    assert add_job(work).build_select == ("weekly",)


def test_a_second_click_on_a_written_file_goes_on(guide: Guide) -> None:
    """A double click: the file is on disk as the tool wrote it, so the POST is done."""
    _clean(guide)
    guide.get(_url("file_sources", 0))
    assert _post(guide, _url("file_sources", 0), {}) == _url("file_model", 1)
    assert _post(guide, _url("file_sources", 0), {}) == _url("file_model", 1)
    assert _work(guide).written == [CLEAN_FILES[0][1]]
    first = guide.project / CLEAN_FILES[0][1]
    assert first.read_text(encoding="utf-8") == _new_text(guide, 0)


# ---------------------------------------------------------------- team files


TEAM_MODEL = "models/staging/shop/stg_shop__orders.sql"


def test_a_model_that_has_the_path_of_a_team_model_is_refused_before_any_write(
    guide: Guide,
) -> None:
    """The add job adds new files only: it never writes over a model of the team.

    The path is final only at the write: the area page and the folder cards
    can move a model. So the set check before the first write refuses it.
    """
    theirs = (guide.project / TEAM_MODEL).read_text(encoding="utf-8")
    _start(guide, "INSERT INTO stg_shop__orders SELECT * FROM shop.orders", {})
    files = guide_files.preview_files(_work(guide))
    assert [(f.kind, f.path) for f in files] == [
        ("model", TEAM_MODEL),
        # The purpose from the area page is the description of the end model.
        ("schema", TEAM_MODEL.removesuffix(".sql") + ".yml"),
    ]
    guide.get(_url("file_model", 0))
    root = parse(_post(guide, _url("file_model", 0), {}, status=200))
    assert _texts(root, "page.add.file_exists") == [
        copy.text("page.add.file_exists", path=TEAM_MODEL)
    ]
    assert (guide.project / TEAM_MODEL).read_text(encoding="utf-8") == theirs
    assert _work(guide).written == []


@pytest.mark.parametrize("taken", [3, 4], ids=["model_sql", "model_yml"])
def test_a_model_file_that_the_project_has_refuses_before_any_write(
    guide: Guide, taken: int
) -> None:
    """The project got the file after the paste: the set check refuses the first write."""
    _clean(guide)
    rel = CLEAN_FILES[taken][1]
    (guide.project / rel).write_text("theirs\n", encoding="utf-8")
    guide.get(_url("file_sources", 0))
    root = parse(_post(guide, _url("file_sources", 0), {}, status=200))
    assert _texts(root, "page.add.file_exists") == [copy.text("page.add.file_exists", path=rel)]
    assert not (guide.project / CLEAN_FILES[0][1]).exists()
    assert (guide.project / rel).read_text(encoding="utf-8") == "theirs\n"
    assert _work(guide).written == []


@pytest.mark.parametrize(
    ("table", "team_file"),
    [
        ("stg_shop__customers", "models/staging/shop/stg_shop__customers.sql"),
        ("STG_SHOP__CUSTOMERS", "models/staging/shop/stg_shop__customers.sql"),
        ("country_codes", "seeds/country_codes.csv"),
    ],
    ids=["team_model", "team_model_other_case", "team_seed"],
)
def test_a_model_with_the_name_of_a_team_model_in_another_folder_is_refused(
    guide: Guide, table: str, team_file: str
) -> None:
    """Two models with one name break `dbt parse`, in any two folders.

    The new model goes to models/marts/marketing, and the team's file with that name
    is in another folder, so the path check finds nothing. The name is final only
    at the write (the area page and the folder cards can add a prefix), so the
    set check before the first write refuses it.
    """
    _start(guide, f"INSERT INTO {table} {COUNTS}", {})
    files = guide_files.preview_files(_work(guide))
    (model,) = [f for f in files if f.kind == "model"]
    assert model.path.casefold() == f"models/marts/marketing/{table}.sql".casefold()
    assert model.path != team_file
    for i, item in enumerate(files):
        guide.get(_url(f"file_{item.kind}", i))
    root = parse(_post(guide, _url(f"file_{files[0].kind}", 0), {}, status=200))
    # The text names the team's own spelling of the name.
    name = team_file.rsplit("/", 1)[1].rsplit(".", 1)[0]
    assert _texts(root, "page.add.name_taken") == [
        copy.text("page.add.name_taken", model=name, path=team_file)
    ]
    for item in files:
        assert not (guide.project / item.path).exists(), item.path
    assert _work(guide).written == []


def test_a_model_with_a_new_name_passes_the_name_check(guide: Guide) -> None:
    """The name check refuses only a name that the team uses: a new name writes."""
    _start(guide, f"INSERT INTO order_counts {COUNTS}", {})
    files = guide_files.preview_files(_work(guide))
    guide.get(_url(f"file_{files[0].kind}", 0))
    assert _post(guide, _url(f"file_{files[0].kind}", 0), {}) is not None
    assert _work(guide).written == [files[0].path]


# ---------------------------------------------------------------- names


@pytest.mark.parametrize(
    "table",
    ["a" * 300, "a//b", "../" * 16 + "tmp/x", "a/b", "my table", ".git", "../../../../escape_m"],
    ids=["long", "double_slash", "up_to_tmp", "slash", "space", "dot_git", "up"],
)
def test_a_table_name_that_cannot_name_a_model_is_refused_on_the_paste_page(
    guide: Guide, table: str
) -> None:
    """The engine refuses the statement: the paste page shows why, and the job goes on.

    The table becomes a model of the same name, and a model is a file of that
    name. The refusal names the table and says to rename it. No later page
    opens, and a good paste after it opens the area page.
    """
    guide.get("/guide/add/paste")
    sql = f'CREATE TABLE "{table}" AS {COUNTS}'
    response = guide.client.post("/guide/add/paste", data={"sql": sql, "name": "weekly"})
    assert response.status_code == 200
    root = parse(response.get_data(as_text=True))
    assert _texts(root, "page.paste.no_model") == [copy.text("page.paste.no_model")]
    assert _engine(root) == [squash(copy.text("engine.bad_model_name", table=table, max="100"))]
    assert _work(guide).session is None
    assert guide.client.get("/guide/add/paste").status_code == 200
    _start(guide, COUNTS, {})
    assert _work(guide).session is not None
    assert _files(guide)


# ---------------------------------------------------------------- team files


def test_a_team_sources_file_that_declares_no_source_is_not_written_over(guide: Guide) -> None:
    """The team has models/staging/shop/sources.yml with notes and no source.

    The project map knows a .yml file only when it declares something, so the
    engine does not know this file. The sources file of the change takes the
    next free name, and each write leaves the team file as it was.
    """
    team = guide.project / "models/staging/shop/sources.yml"
    notes = "# Team notes: keep the shop sources in _shop__sources.yml.\nversion: 2\n"
    team.write_text(notes, encoding="utf-8")
    _git(guide.project, "add", "models/staging/shop/sources.yml")
    _git(guide.project, "commit", "-q", "-m", "team notes")
    # The work branch starts from the default branch of `origin`.
    _git(guide.project, "push", "-q", "origin", "HEAD")
    _clean(guide)
    expected = [("file_sources", "models/staging/shop/sources_dbtw.yml"), *CLEAN_FILES[1:]]
    shown = guide_files.preview_files(_work(guide))
    assert [(f"file_{f.kind}", f.path) for f in shown] == expected
    _write_first(guide, expected, len(expected))
    assert team.read_text(encoding="utf-8") == notes
    for item in shown:
        assert (guide.project / item.path).read_text(encoding="utf-8") == item.content


# ---------------------------------------------------------------- files on disk


def _map_with_weekly(guide: Guide) -> None:
    """Give the guide the map that `dbt parse` makes after the tool wrote weekly."""
    _state(guide).project_map = load_map(
        guide.project,
        edited_map(
            guide.project,
            "guide_shop",
            models={
                "models/staging/shop/stg_shop__orders.sql": None,
                "models/staging/shop/stg_shop__customers.sql": None,
                "models/marts/marketing/fct_orders.sql": "table",
                "models/marts/marketing/dim_customers.sql": "table",
                # The folder sets +materialized: table in dbt_project.yml, as
                # for the other models of the folder. weekly has no config of
                # its own: it takes the default of the folder (issue #74).
                "models/marts/marketing/weekly.sql": "table",
            },
            sources=[
                ("models/staging/shop/_shop__sources.yml", "shop", "orders"),
                ("models/staging/shop/_shop__sources.yml", "shop", "customers"),
            ],
            reads={
                "stg_shop__orders": ["shop.orders"],
                "stg_shop__customers": ["shop.customers"],
                "fct_orders": ["stg_shop__orders"],
                "dim_customers": ["stg_shop__customers"],
                "weekly": ["stg_shop__orders"],
            },
        ),
    )


@pytest.mark.parametrize("new_map", [False, True], ids=["same_map", "map_after_parse"])
def test_a_new_paste_of_the_same_sql_writes_over_the_file_with_the_same_text(
    guide: Guide, new_map: bool
) -> None:
    """Decision for a file that the tool wrote for an earlier paste: a new paste
    is new work, and the work does not know that file. When the file on disk has
    the text that the new work writes, the write changes nothing, so the tool
    writes it. The map after the parse has the model at that path: that is the
    same file, not a team model of the same name in another folder.
    """
    _start(guide, COUNTS, {})
    # The model file, then its .yml with the purpose from the area page.
    item, _yml = guide_files.preview_files(_work(guide))
    assert item.path == "models/marts/marketing/weekly.sql"
    guide.get(_url("file_model", 0))
    _post(guide, _url("file_model", 0), {})
    if new_map:
        _map_with_weekly(guide)
    _start(guide, COUNTS, {})
    again, _yml = guide_files.preview_files(_work(guide))
    assert again == item
    guide.get(_url("file_model", 0))
    assert _post(guide, _url("file_model", 0), {}) != _url("file_model", 0)
    assert _work(guide).written == [item.path]
    assert (guide.project / item.path).read_text(encoding="utf-8") == item.content


def test_a_new_paste_on_the_same_branch_writes_over_an_earlier_file(guide: Guide) -> None:
    """Issue #95. After a failed build the run page says "change your SQL and
    paste it again". The new paste makes the same file with other text: it is
    the person's own earlier work on this branch, so the write goes on. It
    used to refuse with "The project already has the file", a dead end."""
    _start(guide, COUNTS, {})
    item, _yml = guide_files.preview_files(_work(guide))
    guide.get(_url("file_model", 0))
    _post(guide, _url("file_model", 0), {})
    _start(guide, COUNTS.replace("count(*) AS n", "count(*) AS orders"), {})
    again, _yml = guide_files.preview_files(_work(guide))
    assert again.path == item.path and again.content != item.content
    root = guide.get(_url("file_model", 0))
    assert _texts(root, "page.add.file_exists") == []
    assert _post(guide, _url("file_model", 0), {}) != _url("file_model", 0)
    assert (guide.project / item.path).read_text(encoding="utf-8") == again.content


@pytest.mark.parametrize("new_map", [False, True], ids=["same_map", "map_after_parse"])
def test_a_new_paste_after_a_clean_copy_makes_the_same_files_again(
    guide: Guide, new_map: bool
) -> None:
    """Issue #95, the dagster walk. The earlier paste wrote a clean copy and a
    sources file. The new paste writes them again at the same paths: the
    sources file is not put beside the old one (two declarations of one
    table fail dbt parse), and the clean copy of the person is not "your
    team's" model that the new paste could use."""
    _clean(guide)
    _write_first(guide, CLEAN_FILES, len(CLEAN_FILES))
    if new_map:
        _map_with_clean_copy(guide)
    _start(
        guide,
        CLEAN.replace("AS total", "AS paid"),
        {
            "assemble.clean_copy.weekly.shop.payments": "accept",
            "assemble.key.weekly": "key_yes:customer_id",
        },
    )
    paths = [item.path for item in guide_files.preview_files(_work(guide))]
    assert paths == [path for _key, path in CLEAN_FILES]
    session = _work(guide).session
    assert session is not None
    cards = [decision for _m, group in cards_by_model(session.current()) for decision in group]
    keys = {decision.key for decision in cards}
    assert "assemble.clean_copy.weekly.shop.payments" in keys
    assert "assemble.reuse.weekly.shop.payments" not in keys
    root = guide.get(_url("file_sources", 0))
    assert _texts(root, "page.add.file_exists") == []
    for n, (key, _path) in enumerate(CLEAN_FILES):
        guide.get(_url(key, n))
        assert _post(guide, _url(key, n), {}) != _url(key, n)
    weekly = (guide.project / CLEAN_FILES[3][1]).read_text(encoding="utf-8")
    assert "AS paid" in weekly


def _map_with_clean_copy(guide: Guide) -> None:
    """The map that `dbt parse` makes after the tool wrote the CLEAN files."""
    _state(guide).project_map = load_map(
        guide.project,
        edited_map(
            guide.project,
            "guide_shop",
            models={
                "models/staging/shop/stg_shop__orders.sql": None,
                "models/staging/shop/stg_shop__customers.sql": None,
                "models/marts/marketing/fct_orders.sql": "table",
                "models/marts/marketing/dim_customers.sql": "table",
                "models/staging/shop/stg_shop__payments.sql": None,
                "models/marts/marketing/weekly.sql": "table",
            },
            sources=[
                ("models/staging/shop/_shop__sources.yml", "shop", "orders"),
                ("models/staging/shop/_shop__sources.yml", "shop", "customers"),
                ("models/staging/shop/sources.yml", "shop", "payments"),
            ],
            reads={
                "stg_shop__orders": ["shop.orders"],
                "stg_shop__customers": ["shop.customers"],
                "fct_orders": ["stg_shop__orders"],
                "dim_customers": ["stg_shop__customers"],
                "stg_shop__payments": ["shop.payments"],
                "weekly": ["stg_shop__orders", "stg_shop__payments"],
            },
        ),
    )


def test_a_new_paste_on_another_branch_does_not_write_over_an_earlier_file(
    guide: Guide,
) -> None:
    """On another branch a file at an earlier path is not the earlier work of
    the person, so the new paste forgets the earlier paths."""
    _start(guide, COUNTS, {})
    guide.get(_url("file_model", 0))
    _post(guide, _url("file_model", 0), {})
    work = _work(guide)
    _out(guide.project, "stash", "-q", "-u")
    _out(guide.project, "switch", "-q", "-c", "elsewhere")
    _paste(guide, COUNTS, "weekly")
    assert work.earlier == {}
    assert work.earlier_branch is None


def test_a_file_made_by_hand_after_the_first_write_is_not_written_over(guide: Guide) -> None:
    """The set check runs before the first write. A file that the person makes
    after it, at the path of a later file, is refused at its own write, also
    when the page showed it (the digest rule passes)."""
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    hand = guide.project / CLEAN_FILES[1][1]
    hand.write_text("select 1 as mine\n", encoding="utf-8")
    guide.get(_url("file_model", 1))
    root = parse(_post(guide, _url("file_model", 1), {}, status=200))
    assert _texts(root, "page.file.exists") == [
        copy.text("page.file.exists", path=CLEAN_FILES[1][1])
    ]
    assert hand.read_text(encoding="utf-8") == "select 1 as mine\n"
    assert _work(guide).written == [CLEAN_FILES[0][1]]
    # The person moves the file away: the write goes on.
    hand.unlink()
    guide.get(_url("file_model", 1))
    assert _post(guide, _url("file_model", 1), {}) == _url("file_schema", 2)


def test_the_page_of_a_written_file_changed_by_hand_shows_the_change(guide: Guide) -> None:
    """The page says "changed by you", shows the diff of the text that the tool
    wrote against the file on disk, and offers no write."""
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    _change_by_hand(guide, 0)
    root = guide.get(_url("file_sources", 0))
    assert _texts(root, "page.file.changed_by_you") == [copy.text("page.file.changed_by_you")]
    assert _texts(root, "page.file.written") == []
    assert _forms(root) == []
    added = [line for line in _diff(root) if line.startswith("+") and not line.startswith("+++")]
    removed = [line for line in _diff(root) if line.startswith("-") and not line.startswith("---")]
    assert added == ["+" + HAND.rstrip("\n")]
    assert removed == []


def test_the_page_of_a_written_file_as_the_tool_wrote_it_shows_no_change(guide: Guide) -> None:
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    root = guide.get(_url("file_sources", 0))
    assert _texts(root, "page.file.written") == [copy.text("page.file.written")]
    assert _texts(root, "page.file.changed_by_you") == []
    assert _diff(root) == []
    assert _forms(root) == []


def test_a_written_file_changed_by_hand_is_not_written_over(guide: Guide) -> None:
    """A POST to its page (an old tab) is done, and the change of the person stays."""
    _clean(guide)
    _write_first(guide, CLEAN_FILES, 1)
    mine = _change_by_hand(guide, 0)
    guide.get(_url("file_sources", 0))
    assert _post(guide, _url("file_sources", 0), {}) == _url("file_model", 1)
    assert (guide.project / CLEAN_FILES[0][1]).read_text(encoding="utf-8") == mine
    assert _work(guide).written == [CLEAN_FILES[0][1]]


def test_a_written_file_changed_by_hand_is_refused_for_a_new_paste(guide: Guide) -> None:
    """A new paste is new work: it did not write the changed file, so the file
    is a file of the team, and the set check refuses to write over it."""
    _start(guide, COUNTS, {})
    item, _yml = guide_files.preview_files(_work(guide))
    guide.get(_url("file_model", 0))
    _post(guide, _url("file_model", 0), {})
    mine = _change_by_hand(guide, 0)
    _start(guide, COUNTS, {})
    guide.get(_url("file_model", 0))
    root = parse(_post(guide, _url("file_model", 0), {}, status=200))
    assert _texts(root, "page.add.file_exists") == [
        copy.text("page.add.file_exists", path=item.path)
    ]
    assert (guide.project / item.path).read_text(encoding="utf-8") == mine
    assert _work(guide).written == []


# ---------------------------------------------------------------- the purpose

# What the person typed on the area page, with spaces and a line break.
PURPOSE = "  Order counts for each\n  customer, for the weekly review.  "
DESCRIBED = "Order counts for each customer, for the weekly review."


def _described(guide: Guide, sql: str, answers: dict[str, str], subject: str = PURPOSE) -> None:
    _paste(guide, sql, "weekly")
    assert _pick_if_offered(guide, "models/marts/marketing", subject).startswith("/guide/add/")
    _post(guide, BRANCH, {})
    session = _work(guide).session
    assert session is not None
    for key, answer in answers.items():
        session.answer(key, answer)
    _answer_the_rest(session)


def _description(text: str, model: str) -> str | None:
    (entry,) = [m for m in yaml.safe_load(text)["models"] if m["name"] == model]
    return entry.get("description")


def test_the_purpose_is_the_description_of_the_end_model(guide: Guide) -> None:
    """The key is not known, so the engine knows no fact: the purpose is the
    only description, and it alone makes the model .yml file."""
    _described(guide, COUNTS, {"assemble.key.weekly": "key_unknown"})
    shown = guide_files.preview_files(_work(guide))
    paths = [f.path for f in shown]
    assert paths == ["models/marts/marketing/weekly.sql", "models/marts/marketing/weekly.yml"]
    root = guide.get(_url("file_schema", 1))
    added = [line for line in _diff(root) if line.startswith("+") and not line.startswith("+++")]
    assert f"+    description: {DESCRIBED}" in added
    _write_first(guide, [("file_model", paths[0]), ("file_schema", paths[1])], 2)
    written = (guide.project / paths[1]).read_text(encoding="utf-8")
    assert _description(written, "weekly") == DESCRIBED


def test_the_purpose_describes_the_end_model_and_not_the_clean_copy(guide: Guide) -> None:
    """The clean copy keeps the fact of the engine. The person's words replace
    the grain fact of the end model ("One row for each customer_id.")."""
    _described(
        guide,
        CLEAN,
        {
            "assemble.clean_copy.weekly.shop.payments": "accept",
            "assemble.key.weekly": "key_yes:customer_id",
        },
    )
    files = {f.path: f.content for f in guide_files.preview_files(_work(guide))}
    staging = files["models/staging/shop/stg_shop__payments.yml"]
    assert _description(staging, "stg_shop__payments") == (
        "A clean copy of the raw table shop.payments."
    )
    end = files["models/marts/marketing/weekly.yml"]
    assert _description(end, "weekly") == DESCRIBED


def test_a_purpose_that_dbt_would_run_as_code_is_refused_on_the_area_page(guide: Guide) -> None:
    _paste(guide, COUNTS, "weekly")
    form = {"subject": "Totals {{ var('x') }}"}
    if page_body(guide.get("/guide/add/area_pick")).all(has("name", "area")):
        form["area"] = "models/marts/marketing"
    root = parse(_post(guide, "/guide/add/area_pick", form, 200))
    (reason,) = _engine(root)
    assert reason.startswith("The description of weekly has “{{ var('x') }}”.")
    work = _work(guide)
    assert work.subject == ""
    # The work goes on: a purpose with no code is kept.
    assert _pick_if_offered(guide, "models/marts/marketing", "Totals").startswith("/guide/add/")
    assert work.subject == "Totals"


def _team_file_in_the_map(guide: Guide) -> str:
    """The map says that the team describes both marketing models in _marketing.yml.

    The `guide_manifest` fixture leaves the `patch_path` out. It goes back in
    the manifest itself, so each parse after a write keeps it.
    """
    rel = "models/marts/marketing/_marketing.yml"
    data = json.loads(guide.manifest.read_text(encoding="utf-8"))
    for node in data["nodes"].values():
        if node.get("original_file_path", "").startswith("models/marts/marketing/"):
            node["patch_path"] = f"guide_shop://{rel}"
    guide.manifest.write_text(json.dumps(data), encoding="utf-8")
    _state(guide).project_map = load_map(guide.project, guide.manifest)
    return rel


def test_the_entry_of_the_new_model_goes_into_the_team_file_of_the_folder(guide: Guide) -> None:
    """Issue #102: the team keeps one .yml file for the folder, so the tool adds to it."""
    rel = _team_file_in_the_map(guide)
    team = (guide.project / rel).read_text(encoding="utf-8")
    _start(guide, COUNTS, {})
    files = _files(guide)
    assert [key for key, _n in files] == ["file_model", "file_schema"]
    preview = guide_files.preview_files(_work(guide))
    assert [item.path for item in preview] == ["models/marts/marketing/weekly.sql", rel]
    assert preview[1].content.startswith(team)
    root = guide.get(_url("file_schema", 1))
    shared = "page.file_schema.lead.shared"
    assert _lead(root) == (shared, copy.text(shared))
    added = [line for line in _diff(root) if line.startswith("+") and not line.startswith("+++")]
    assert added[0] == "+  - name: weekly"
    # The team file is not "taken": both writes go through, and the team's
    # lines stay as they were.
    _write_first(guide, [("file_model", ""), ("file_schema", rel)], 2)
    written = (guide.project / rel).read_text(encoding="utf-8")
    assert written.startswith(team)
    assert [e["name"] for e in yaml.safe_load(written)["models"]] == [
        "fct_orders",
        "dim_customers",
        "weekly",
    ]
    assert _work(guide).written == ["models/marts/marketing/weekly.sql", rel]


def test_a_team_file_changed_after_the_paste_is_still_refused(guide: Guide) -> None:
    """The new text must be the file on disk with the entry at its end.

    The page showed the file, and then a team line came at the end of it.
    """
    rel = _team_file_in_the_map(guide)
    _start(guide, COUNTS, {})
    guide.get(_url("file_schema", 1))
    with (guide.project / rel).open("a", encoding="utf-8") as team:
        team.write("  - name: fct_returns\n")
    guide.get(_url("file_model", 0))
    root = parse(_post(guide, _url("file_model", 0), {}, status=200))
    assert _texts(root, "page.add.file_exists") == [copy.text("page.add.file_exists", path=rel)]
    assert _work(guide).written == []
