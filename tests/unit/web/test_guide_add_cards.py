"""Add pages 5 and 6: what your SQL does, and one page for each card.

Spec 16.2 "Add a new model" pages 5 and 6, 15.2.2, 15.2.3. Each test drives
the Flask app over a copy of `guide_shop`, as `test_guide_add_start` does:
paste, pick the area, start the branch (git runs for real), then the pages of
this task.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.web.test_guide_add_start import (
    _engine,
    _pick,
    _post,
    _texts,
    _work,
    primaries,
)
from tests.unit.web.test_guide_routes import (
    TERMS,
    El,
    Guide,
    _add_origin,
    _guide,
    body_text,
    has,
    page_body,
    parse,
    squash,
)
from werkzeug.datastructures import MultiDict

from dbtw.core import copy
from dbtw.core.guide import ADD_PAGES, check_instances
from dbtw.core.teach import GUIDE_TERMS, terms_in
from dbtw.web.guide_add import instances
from dbtw.web.guide_cards import after_answer, cards, named, submitted_columns

PASTE = "/guide/add/paste"
BRANCH = "/guide/add/branch"
DECLARED = {page.key: page for page in ADD_PAGES}

# One model. Two reuse cards (stg_shop__orders can be reused; the reuse of
# stg_shop__customers offers only "decline"), the prefix card (the models of
# models/marts/marketing start with dim_ or fct_), then the key card.
WEEKLY = (
    "SELECT o.customer_id, sum(o.amount) AS total FROM shop.orders o\n"
    "JOIN shop.customers c ON c.id = o.customer_id GROUP BY o.customer_id\n"
)
# One model. A clean copy of shop.refunds, whose CTE holds a list that can be
# a seed; the reuse of stg_shop__orders; the prefix card; the key card; the
# seed card.
PAID = (
    "CREATE TABLE paid AS WITH x AS (SELECT id, CASE kind WHEN 1 THEN 'one' "
    "WHEN 2 THEN 'two' WHEN 3 THEN 'three' WHEN 4 THEN 'four' WHEN 5 THEN 'five' END "
    "AS kind_name FROM shop.refunds) SELECT o.id, x.kind_name FROM shop.orders AS o "
    "JOIN x ON x.id = o.id\n"
)
# Two models: order_log (a MERGE: an incremental model) and totals. Both go
# in models/marts/marketing, so each has a prefix card.
MERGE = (
    "MERGE INTO order_log t USING (SELECT o.id AS order_id, o.amount FROM shop.orders o "
    "JOIN shop.payments p ON p.order_id = o.id) s ON t.order_id = s.order_id "
    "WHEN MATCHED THEN UPDATE SET amount = s.amount "
    "WHEN NOT MATCHED THEN INSERT (order_id, amount) VALUES (s.order_id, s.amount);\n"
    "CREATE TABLE totals AS SELECT order_id, sum(amount) AS total FROM order_log "
    "GROUP BY order_id;\n"
)
# Two models: a TRUNCATE + INSERT (stg_daily), and big, which reads it.
DAILY = (
    "TRUNCATE TABLE daily;\n"
    "INSERT INTO daily SELECT ordered_at, sum(amount) AS total FROM shop.orders "
    "GROUP BY ordered_at;\n"
    "CREATE TABLE big AS SELECT d.ordered_at, d.total FROM daily d "
    "JOIN shop.customers c ON 1 = 1;\n"
)


@pytest.fixture
def guide(guide_project: Path, guide_manifest: Path, tmp_path: Path) -> Guide:
    made = _guide(guide_project, guide_manifest, tmp_path)
    _add_origin(made)
    made.ready()
    return made


def _start(guide: Guide, sql: str, name: str, *, read: bool = True) -> None:
    """Paste `sql`, pick the marts folder and start the branch.

    With `read`, open each sql page, as the person does before the cards.
    """
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": sql, "name": name})
    _pick(guide, "models/marts/marketing")
    _post(guide, BRANCH, {})
    for page, n in instances(_work(guide)) if read else ():
        if page.key == "sql":
            guide.get(f"/guide/add/sql?n={n}")


def _cards(guide: Guide) -> list[str]:
    """The URL of each card instance, in card order, as `_card_keys`.

    The page list holds the cards in the order of the walk
    (`guide_cards.walk`), which can differ from card order, and the `n` of a
    card names it for the life of the work (`guide_cards.number`).
    """
    work = _work(guide)
    found = {
        named(work, "card", n): f"/guide/add/{page.key}?n={n}"
        for page, n in instances(work)
        if page.repeat == "card"
    }
    return [found[key] for key in _card_keys(guide)]


def _card_keys(guide: Guide) -> list[str]:
    return [d.key for d in cards(_work(guide))]


def _next(root: El) -> El:
    (link,) = page_body(root).all(has("data-link", "next"))
    return link


def _stands(root: El) -> str:
    """The answer that stands on a card with no answer: the one with the mark."""
    (item,) = page_body(root).all(lambda e: e.attrs.get("class") == "chosen")
    (radio,) = item.all(has("name", "kind"))
    return radio.attrs["value"]


def _question(root: El) -> str:
    (heading,) = page_body(root).all(lambda e: e.tag == "h2")
    return squash(heading.text())


def _key(guide: Guide, url: str) -> str:
    """The Decision key that the card page at `url` sends with its answer."""
    return named(_work(guide), "card", int(url.rsplit("n=", 1)[1]))


def _answer(guide: Guide, url: str, kind: str, **more: str) -> str:
    return _post(guide, url, {"kind": kind, "key": _key(guide, url), **more})


# ---------------------------------------------------------------- page 5


def test_sql_page_lists_steps_and_non_select_statements(guide: Guide) -> None:
    _start(guide, DAILY, "nightly", read=False)
    root = guide.get("/guide/add/sql?n=0")
    assert _texts(root, "page.sql.model") == [
        copy.text("page.sql.model", model="daily", folder="models/marts/marketing")
    ]
    # daily groups rows, so it is not a clean-up model (issue #101). It goes to
    # the folder of big, which reads it, and that folder builds a table.
    assert _texts(root, "page.sql.setting.default") == [copy.text("page.sql.setting.default")]
    # daily groups the rows of one raw table, and the team's stg_shop__orders
    # reads that table: its one read is a step for the reuse card (issue #98).
    assert _texts(root, "page.sql.no_steps") == []
    assert _texts(root, "page.sql.steps.direct") == [copy.text("page.sql.steps.direct")]
    (step,) = page_body(root).all(has("data-item", "step"))
    assert [squash(e.text()) for e in step.all(has("data-project", "name"))] == [
        "orders",
        "shop.orders",
    ]
    shown = [squash(e.text()) for e in page_body(root).all(has("data-project", "sql"))]
    assert shown[0].startswith("TRUNCATE TABLE daily")
    assert any(s.startswith("INSERT INTO daily") for s in shown)
    engine = _engine(root)
    assert any(
        line.startswith("The TRUNCATE and the INSERT INTO daily become one model")
        for line in engine
    )
    assert _texts(root, "page.sql.statements") == [copy.text("page.sql.statements")]
    assert _texts(root, "page.sql.statements.one") == []
    # A read-only page: no form, and Next is a link.
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _next(root).attrs["href"] == "/guide/add/sql?n=1"

    root = guide.get("/guide/add/sql?n=1")
    assert _texts(root, "page.sql.model") == [
        copy.text("page.sql.model", model="big", folder="models/marts/marketing")
    ]
    assert _texts(root, "page.sql.setting.default") == [copy.text("page.sql.setting.default")]
    # The one step is in the main SELECT, so the line above it does not
    # call it a WITH part (issue #102).
    assert _texts(root, "page.sql.steps") == []
    assert _texts(root, "page.sql.steps.direct") == [copy.text("page.sql.steps.direct")]
    (step,) = page_body(root).all(has("data-item", "step"))
    names = [squash(e.text()) for e in step.all(has("data-project", "name"))]
    assert names == ["c", "shop.customers"]
    assert squash(step.text()).endswith(
        "big reads the raw table shop.customers directly in its main SELECT, not in a WITH part."
    )
    (statement,) = page_body(root).all(has("data-item", "statement"))
    assert squash(statement.text()).startswith("CREATE TABLE big AS")
    assert "The tool makes the model big" in squash(statement.text())
    # Persona round 6, X7: each engine line of the statement is full
    # sentences, not a line of a log.
    lines = [squash(e.text()) for e in statement.all(has("data-engine"))]
    assert lines
    for line in lines:
        assert line[0].isupper() and line.endswith("."), line
    # Persona round 5, V6: one statement is "this statement", not "these
    # statements ... are not one SELECT".
    assert _texts(root, "page.sql.statements") == []
    assert _texts(root, "page.sql.statements.one") == [copy.text("page.sql.statements.one")]
    assert "not one SELECT" not in copy.text("page.sql.statements.one")
    # No sentence of the engine shows two times in the box of the statement.
    said = [
        s.strip()
        for e in statement.all(has("data-engine"))
        for s in squash(e.text()).split(". ")
        if s.strip()
    ]
    assert len(said) == len(set(said)), said
    # Both sql pages opened: Next on the first one goes past the second one.
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == _cards(guide)[0]


def test_sql_page_of_a_model_from_an_answer_says_so(guide: Guide) -> None:
    _start(guide, PAID, "paid")
    url = _cards(guide)[0]
    assert _card_keys(guide)[0] == "assemble.clean_copy.paid.shop.refunds"
    _answer(guide, url, "accept")
    # The new model gets the next number: sql?n=0 stays the page of paid.
    root = guide.get("/guide/add/sql?n=1")
    # One line says where the model comes from: the answer, not the script.
    assert _texts(root, "page.sql.model") == []
    assert _texts(root, "page.sql.from_answer") == [
        copy.text("page.sql.from_answer", model="stg_shop__refunds", folder="models/staging/shop")
    ]
    assert "script makes" not in body_text(root)
    assert "No statement" not in body_text(root)
    assert page_body(root).all(has("data-item", "step")) == []
    # paid keeps its own page, with the step that reads shop.orders.
    root = guide.get("/guide/add/sql?n=0")
    tables = [squash(e.text()) for e in page_body(root).all(has("data-project", "name"))][2:]
    assert "shop.orders" in tables


# ---------------------------------------------------------------- page 6


def test_two_models_each_get_their_cards(guide: Guide) -> None:
    _start(guide, MERGE, "orders")
    work = _work(guide)
    assert work.session is not None
    sql_pages = [n for page, n in instances(work) if page.key == "sql"]
    assert sql_pages == [0, 1]
    keys = _card_keys(guide)
    assert [k.split(".")[1] for k in keys] == [
        "merge",
        "clean_copy",
        "reuse",
        "prefix",
        "key",
        "prefix",
        "key",
    ]
    urls = _cards(guide)
    assert urls[0].startswith("/guide/add/card_incremental?n=0")
    # Each card page names its own model.
    models: list[str] = []
    for index, url in enumerate(urls):
        root = guide.get(url)
        (said,) = page_body(root).all(has("data-copy", "page.card.model"))
        models.append(squash(said.text()))
        choices = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        # Next is locked until the card has an answer. A card that offers one
        # answer asks nothing, so its Next is a link.
        assert ("href" in _next(root).attrs) == (len(choices) == 1), url
        chosen = _stands(root)
        assert chosen in choices
        nxt = _answer(guide, url, "decline" if "decline" in choices else chosen)
        if index + 1 < len(urls):
            assert nxt == urls[index + 1]
        assert "href" in _next(guide.get(url)).attrs
    assert models == [
        copy.text("page.card.model", model=m) for m in ("order_log",) * 5 + ("totals",) * 2
    ]
    assert set(work.session.answers) == set(keys)


def test_next_is_locked_until_the_card_has_an_answer(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, prefix_card, key_card = _cards(guide)
    root = guide.get(first)
    link = _next(root)
    assert "href" not in link.attrs and link.attrs["aria-disabled"] == "true"
    assert _texts(root, "page.card.next_locked") == [copy.text("page.card.next_locked")]
    # The rail: each step after this card is locked.
    states = {
        squash(e.text()).split(" ", 1)[1]: e.attrs["data-state"] for e in root.all(has("data-step"))
    }
    # All the cards are one step of the rail (spec 16.1.8).
    assert states[copy.text("page.sql_card.step")] == "current"
    assert copy.text("page.card_key.title") not in states
    assert states[copy.text("page.area.title")] == "locked"
    # No later page opens, by GET or POST: each one goes to the first open card.
    for url in (second, prefix_card, key_card, "/guide/add/area", "/guide/add/look"):
        response = guide.client.get(url)
        assert (response.status_code, response.headers["Location"]) == (303, first), url
    response = guide.client.post(key_card, data={"kind": "key_unknown"})
    assert (response.status_code, response.headers["Location"]) == (303, first)
    session = _work(guide).session
    assert session is not None and session.answers == {}
    # An earlier page still opens.
    assert guide.client.get("/guide/add/sql?n=0").status_code == 200

    # One primary button: the action. Next is disabled and not primary.
    assert primaries(root) == [copy.text("page.card.action")]
    assert "primary" not in link.attrs["class"].split()

    assert _answer(guide, first, "decline") == second
    assert _next(guide.get(first)).attrs["href"] == second
    # After the answer, Next is the one primary button. The action stays, to change it.
    assert primaries(guide.get(first)) == [copy.text("guide.nav.next")]
    assert _texts(guide.get(first), "page.card.next_locked") == []
    # The second card offers only "decline": it asks nothing. Its Next is the
    # one primary button, and the person does not have to save the answer.
    root = guide.get(second)
    assert _next(root).attrs["href"] == prefix_card
    assert primaries(root) == [copy.text("guide.nav.next")]
    assert _texts(root, "page.card.next_locked") == []
    assert "assemble.reuse.weekly.shop.customers" not in session.answers
    assert guide.client.get(prefix_card).status_code == 200
    # The key card is still locked: the prefix card has no answer.
    assert guide.client.get(key_card).headers["Location"] == prefix_card
    # After the prefix answer, the guide goes to the key card. It does not go
    # back to the second card: that card opened.
    assert _answer(guide, prefix_card, "no_prefix") == key_card


def test_key_card_takes_ticked_and_typed_columns(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, prefix_card, key_card = _cards(guide)
    _answer(guide, first, "decline")
    _answer(guide, second, "decline")
    _answer(guide, prefix_card, "no_prefix")
    root = guide.get(key_card)
    ticks = [e.attrs["value"] for e in page_body(root).all(has("name", "columns:key_change"))]
    assert ticks == ["customer_id", "total"]
    guide.client.post(
        key_card,
        data=MultiDict(
            [
                ("kind", "key_change"),
                ("key", "assemble.key.weekly"),
                ("columns:key_change", "customer_id"),
                ("typed:key_change", " total, customer_id "),
                # A picker of another option is not part of this answer.
                ("columns:key_yes:customer_id", "total"),
            ]
        ),
    )
    session = _work(guide).session
    assert session is not None
    assert session.answers["assemble.key.weekly"] == ("key_change", ("customer_id", "total"))
    root = guide.get(key_card)
    checked = [e.attrs["value"] for e in page_body(root).all(has("checked"))]
    assert "customer_id" in checked and "total" in checked
    assert _texts(root, "page.card.chosen") == [copy.text("page.card.chosen")]


def test_answer_that_removes_a_card_takes_its_page_away(guide: Guide) -> None:
    _start(guide, PAID, "paid")
    before = _card_keys(guide)
    assert before == [
        "assemble.clean_copy.paid.shop.refunds",
        "assemble.reuse.paid.shop.orders",
        "assemble.prefix.paid",
        "assemble.key.paid",
        "assemble.seed.paid.kind_name",
    ]
    # Accept the clean copy: the list of the CTE goes with it, so the seed
    # card of paid goes away, and the clean copy gets its own model and two
    # cards. The guide goes to the sql page of the new model, and its Next
    # goes to the first card with no answer.
    landed = _answer(guide, _cards(guide)[0], "accept")
    assert landed == "/guide/add/sql?n=1"
    landed = _next(guide.get(landed)).attrs["href"]
    after = _card_keys(guide)
    assert "assemble.seed.paid.kind_name" not in after
    assert after == [
        "assemble.key.stg_shop__refunds",
        "assemble.seed.stg_shop__refunds.kind_name",
        *before[:4],
    ]
    # The new cards get the next numbers: the URL of each old card stays.
    assert landed == _cards(guide)[0] == "/guide/add/card_key?n=5"
    _answer(guide, landed, "key_unknown")
    _answer(guide, _cards(guide)[1], "decline")
    # Decline it again: the two cards of the clean copy go, and the answer to
    # its key card is dropped. The next page names the dropped answer once.
    url = _cards(guide)[2]
    assert squash(page_body(guide.get(url)).text()).find("shop.refunds") >= 0
    _answer(guide, url, "decline")
    assert _card_keys(guide) == before
    root = guide.get(_cards(guide)[0])
    dropped = [squash(e.text()) for e in page_body(root).all(has("data-project", "dropped"))]
    assert dropped == [
        "assemble.key.stg_shop__refunds",
        "assemble.seed.stg_shop__refunds.kind_name",
    ]


def _answer_all(guide: Guide) -> None:
    """Answer each open card, first to last: "decline" where it is offered, else
    the answer that the tool proposes. An answer can add cards, so look again."""
    session = _work(guide).session
    assert session is not None
    for _round in range(20):
        pairs = zip(_cards(guide), _card_keys(guide), strict=True)
        urls = [url for url, key in pairs if key not in session.answers]
        if not urls:
            return
        root = guide.get(urls[0])
        choices = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        chosen = _stands(root)
        _answer(guide, urls[0], "decline" if "decline" in choices else chosen)
    raise AssertionError("the cards did not settle in 20 answers")


def test_an_old_card_page_answers_its_own_card_after_another_tab_adds_one(
    guide: Guide,
) -> None:
    """Two tabs: tab B adds a card before the card that tab A shows.

    The `n` of a card names it for the life of the work, so the URL of tab A
    still names its card, and its answer goes to that card. The models carry
    the team prefix fct_, so no prefix card sits between the key cards.
    """
    prefixed = MERGE.replace("order_log", "fct_order_log").replace("totals", "fct_totals")
    _start(guide, prefixed, "orders")
    _answer_all(guide)
    old_url = _cards(guide)[4]
    assert old_url == "/guide/add/card_key?n=4"
    # Tab A shows the key card of fct_totals, and its form names that card.
    root = guide.get(old_url)
    hidden = [(e.attrs["type"], e.attrs["value"]) for e in page_body(root).all(has("name", "key"))]
    assert hidden == [("hidden", "assemble.key.fct_totals")]
    # Tab B accepts the clean copy and answers its new key card.
    _answer(guide, _cards(guide)[1], "accept")
    assert _card_keys(guide)[0] == "assemble.key.stg_shop__payments"
    assert _cards(guide)[0] == "/guide/add/card_key?n=5"
    _answer(guide, _cards(guide)[0], "key_unknown")
    assert _card_keys(guide)[4] == "assemble.key.fct_order_log"
    session = _work(guide).session
    assert session is not None
    # Tab A sends its answer for fct_totals to its own URL: fct_totals gets it.
    _post(guide, old_url, {"kind": "key_yes:order_id", "key": "assemble.key.fct_totals"})
    assert session.answers["assemble.key.fct_totals"][0] == "key_yes:order_id"
    held = dict(session.answers)
    # A form with the key of another card, or with no key, did not come from
    # this page: it is refused, and no answer changes.
    for sent in (
        {"kind": "key_unknown", "key": "assemble.key.fct_order_log"},
        {"kind": "key_unknown"},
    ):
        root = parse(_post(guide, old_url, sent, status=200))
        assert _texts(root, "page.card.moved") == [copy.text("page.card.moved")]
        assert session.answers == held
    # The page still shows the card of fct_totals.
    hidden = [e.attrs["value"] for e in page_body(root).all(has("name", "key"))]
    assert hidden == ["assemble.key.fct_totals"]
    assert _texts(root, "page.card.model") == [copy.text("page.card.model", model="fct_totals")]


def test_after_an_answer_the_guide_goes_to_the_card_after_it_in_the_new_list(
    guide: Guide,
) -> None:
    """An answer that removes pages before its card does not skip the cards after it."""
    _start(guide, PAID, "paid")
    _answer(guide, _cards(guide)[0], "accept")
    _answer_all(guide)
    assert _card_keys(guide) == [
        "assemble.key.stg_shop__refunds",
        "assemble.seed.stg_shop__refunds.kind_name",
        "assemble.clean_copy.paid.shop.refunds",
        "assemble.reuse.paid.shop.orders",
        "assemble.prefix.paid",
        "assemble.key.paid",
    ]
    # The person goes back and declines the clean copy: its model, its sql
    # page and its two cards go away, all before the answered card. The seed
    # card of paid comes back with no answer. The guide goes past the
    # answered reuse, prefix and key cards to it.
    landed = _answer(guide, _cards(guide)[2], "decline")
    assert _card_keys(guide) == [
        "assemble.clean_copy.paid.shop.refunds",
        "assemble.reuse.paid.shop.orders",
        "assemble.prefix.paid",
        "assemble.key.paid",
        "assemble.seed.paid.kind_name",
    ]
    assert landed == _cards(guide)[4] == "/guide/add/card_seed?n=4"


def test_after_an_answer_the_guide_goes_to_the_first_page_not_seen(guide: Guide) -> None:
    """The first card with no answer, else the first file page: never an answered card."""
    _start(guide, WEEKLY, "weekly")
    guide.get("/guide/add/sql?n=0")
    work = _work(guide)
    shown = instances(work)
    assert after_answer(work, shown) == shown.index((DECLARED["card_reuse"], 0))
    assert _answer(guide, _cards(guide)[0], "decline") == _cards(guide)[1]
    assert _answer(guide, _cards(guide)[1], "decline") == _cards(guide)[2]
    assert _answer(guide, _cards(guide)[2], "no_prefix") == _cards(guide)[3]
    # Back on card 0, a new answer: cards 1 and 2 have their answers, so the
    # guide goes past them to the key card.
    assert _answer(guide, _cards(guide)[0], "decline") == _cards(guide)[3]
    shown = instances(work)
    assert after_answer(work, shown) == shown.index((DECLARED["card_key"], 3))
    _answer(guide, _cards(guide)[3], "key_unknown")
    shown = instances(work)
    assert shown[after_answer(work, shown)][0].repeat == "file"
    assert after_answer(work, shown) == next(
        at for at, (page, _n) in enumerate(shown) if page.repeat == "file"
    )


def test_a_sql_page_that_did_not_open_is_not_seen(guide: Guide) -> None:
    """The person skips the sql page by URL: an answer sends them back to it."""
    _start(guide, WEEKLY, "weekly", read=False)
    landed = _answer(guide, _cards(guide)[0], "decline")
    assert landed == "/guide/add/sql?n=0"
    root = guide.get(landed)
    assert _next(root).attrs["href"] == _cards(guide)[1]


def _numbers(text: str) -> tuple[int, ...]:
    return tuple(int(word) for word in re.findall(r"[0-9]+", text))


def _what(guide: Guide, url: str, root: El) -> str:
    """What the page at `url` shows: the model of a sql page, the key of a card."""
    if "/sql?" in url:
        # The lead names the model first: `page.sql.model` or `page.sql.from_answer`.
        (lead,) = page_body(root).all(has("class", "lead"))
        return squash(lead.all(has("data-project", "name"))[0].text())
    (key,) = page_body(root).all(has("name", "key"))
    return key.attrs["value"]


def _walk(
    guide: Guide, url: str, prefix: str = "no_prefix"
) -> list[tuple[str, str, tuple[int, int]]]:
    """Follow the guide from `url`: answer each card, click Next on each other page.

    Each card gets "accept" (or "Use <model>"), the key "Yes", "I do not
    know" on a key card with no proposal, and `prefix` on a prefix card. The
    default `no_prefix` ("keep the name") renames no model. Stop at the
    first file page. For
    each page, in the order the person sees it: its URL, what it shows
    (`_what`) and its counter as numbers (the step, the place in the step).
    Each page checks that the rail's current step is the counter's step.
    """
    seen: list[tuple[str, str, tuple[int, int]]] = []
    while True:
        assert len(seen) < 30, seen
        root = guide.get(url)
        step, part = _counter(root)
        assert part is not None, url
        place = (_numbers(step)[0], _numbers(part)[0])
        assert _rail_number(root) == place[0], (url, step)
        if "/file_" in url:
            seen.append((url, "", place))
            return seen
        seen.append((url, _what(guide, url, root), place))
        if "/sql?" in url:
            url = _next(root).attrs["href"]
            continue
        session = _work(guide).session
        assert session is not None
        assert seen[-1][1] not in session.answers, ("an answered card", seen)
        kinds = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        chosen = [
            k for k in kinds if k in ("accept", prefix) or k.startswith(("accept:", "key_yes:"))
        ]
        # A key card that proposes no key (the SQL and the team's tests show
        # none) is answered "I do not know".
        (kind,) = chosen or [k for k in kinds if k == "key_unknown"]
        url = _post(guide, url, {"key": seen[-1][1], "kind": kind})


def test_the_walk_of_the_e2e_script_counts_up_and_keeps_each_url(guide: Guide) -> None:
    """The e2e script: accepting the clean copy makes stg_shop__order_items.

    The guide sends the person to the sql page of the new model, then to the
    key card of that model, then past the answered clean copy card. The sql
    pages and the cards are one rail step, and the counter counts its pages
    in the order of the walk (spec 16.1.8): the counter never goes back, and
    no two pages show the same place. The new model gets a new URL: each URL
    shows the same page after the later answers.
    """
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": SCRIPT, "name": "segment_totals"})
    _pick(guide, "models/marts/marketing", "Segment totals")
    url = _post(guide, BRANCH, {})
    seen = _walk(guide, url)
    assert [(u, what) for u, what, _place in seen] == [
        ("/guide/add/sql?n=0", "segment_totals"),
        ("/guide/add/card_clean_copy?n=0", "assemble.clean_copy.segment_totals.shop.order_items"),
        ("/guide/add/sql?n=1", "stg_shop__order_items"),
        ("/guide/add/card_key?n=5", "assemble.key.stg_shop__order_items"),
        ("/guide/add/card_reuse?n=1", "assemble.reuse.segment_totals.shop.orders"),
        ("/guide/add/card_other?n=2", "assemble.prefix.segment_totals"),
        ("/guide/add/card_key?n=3", "assemble.key.segment_totals"),
        ("/guide/add/card_seed?n=4", "assemble.seed.segment_totals.segments"),
        ("/guide/add/file_sources?n=0", ""),
    ]
    places = [place for _u, _what, place in seen]
    sql_step = places[0][0]
    assert places == [(sql_step, part) for part in range(1, 9)] + [(sql_step + 1, 1)]
    assert places == sorted(set(places))
    # Each URL shows the same model or card after all the answers.
    for page_url, what, _place in seen[:-1]:
        assert _what(guide, page_url, guide.get(page_url)) == what, page_url
    work = _work(guide)
    assert [d.key.split(".")[1] for d in cards(work)] == [
        "key",
        "clean_copy",
        "reuse",
        "prefix",
        "key",
        "seed",
    ]
    assert [name for kind, name in work.seen if kind == "sql"] == [
        "segment_totals",
        "stg_shop__order_items",
    ]


def test_a_prefix_answer_keeps_the_url_of_the_sql_page_of_the_renamed_model(
    guide: Guide,
) -> None:
    """The e2e script with the answer fct_ on the prefix card.

    The answer renames segment_totals to fct_segment_totals after its sql
    page opened. The model is the same model: its sql page keeps its URL and
    does not open again as a new page, and the counter does not show one
    place twice.
    """
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": SCRIPT, "name": "segment_totals"})
    _pick(guide, "models/marts/marketing", "Segment totals")
    url = _post(guide, BRANCH, {})
    seen = _walk(guide, url, prefix="prefix:fct_")
    assert [u for u, _what, _place in seen] == [
        "/guide/add/sql?n=0",
        "/guide/add/card_clean_copy?n=0",
        "/guide/add/sql?n=1",
        "/guide/add/card_key?n=5",
        "/guide/add/card_reuse?n=1",
        "/guide/add/card_other?n=2",
        "/guide/add/card_key?n=3",
        "/guide/add/card_seed?n=4",
        "/guide/add/file_sources?n=0",
    ]
    places = [place for _u, _what, place in seen]
    sql_step = places[0][0]
    assert places == [(sql_step, part) for part in range(1, 9)] + [(sql_step + 1, 1)]
    work = _work(guide)
    assert work.session is not None
    assert sorted(m.name for m in work.session.current().models) == [
        "fct_segment_totals",
        "stg_shop__order_items",
    ]
    # The URL of the first sql page shows the model with its new name.
    root = guide.get("/guide/add/sql?n=0")
    assert _what(guide, "/guide/add/sql?n=0", root) == "fct_segment_totals"
    assert _counter(root)[1] == copy.text("guide.part.page.position", number="1", total="8")
    # No other sql page names the model.
    guide.get("/guide/add/sql?n=2", 404)
    # The page keeps its seen record by the draft, also when it opens after
    # the rename.
    assert [name for kind, name in work.seen if kind == "sql"] == [
        "segment_totals",
        "stg_shop__order_items",
    ]


# The draft name as a whole name: not inside fct_segment_totals or
# segment_totals_segments (the seed keeps the name from the draft).
_OLD_NAME = re.compile(r"(?<![\w.])segment_totals(?!\w)")


def _keeps_the_name(e: El) -> bool:
    """The answer "keep the name segment_totals" of the prefix card: it names
    the name that the person can go back to, not the model."""
    return e.attrs.get("data-item") == "answer" and bool(
        e.all(lambda i: i.tag == "input" and i.attrs.get("value") == "no_prefix")
    )


def test_after_a_prefix_answer_no_card_or_file_page_names_the_model_by_its_old_name(
    guide: Guide,
) -> None:
    """Persona round 4, U4 (4 of 5): the answer fct_ renames segment_totals to
    fct_segment_totals. Each card page and each file page of the model then
    names it fct_segment_totals. The keys stay the draft keys."""
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": SCRIPT, "name": "segment_totals"})
    _pick(guide, "models/marts/marketing", "Segment totals")
    _walk(guide, _post(guide, BRANCH, {}), prefix="prefix:fct_")
    work = _work(guide)
    pages = [
        f"/guide/add/{page.key}?n={n}"
        for page, n in instances(work)
        if page.repeat == "card" or page.key.startswith("file_")
    ]
    assert len([p for p in pages if "/card_" in p]) == 6, pages
    assert len([p for p in pages if "/file_" in p]) == 8, pages
    found: dict[str, list[str]] = {}
    for url in pages:
        text = squash(page_body(guide.get(url)).text(_keeps_the_name))
        old = [text[max(0, m.start() - 40) : m.end() + 20] for m in _OLD_NAME.finditer(text)]
        if old:
            found[url] = old
    assert not found, "\n".join(f"{url}: {old}" for url, old in found.items())
    # The text names the new name in place of the old one, and the card keeps its draft key.
    (seed_card,) = [p for p in pages if "/card_seed" in p]
    root = guide.get(seed_card)
    assert "The WITH part segments in fct_segment_totals" in squash(page_body(root).text())
    (key,) = page_body(root).all(has("name", "key"))
    assert key.attrs["value"] == "assemble.seed.segment_totals.segments"


def test_next_on_a_sql_page_goes_to_the_first_page_not_seen(guide: Guide) -> None:
    """Back on a sql page after the cards: Next goes to the open card, not card 0."""
    _start(guide, WEEKLY, "weekly")
    guide.get("/guide/add/sql?n=0")
    first, second, prefix_card, key_card = _cards(guide)
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == first
    _answer(guide, first, "decline")
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == second
    _answer(guide, second, "decline")
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == prefix_card
    _answer(guide, prefix_card, "no_prefix")
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == key_card


def test_unoffered_answer_shows_the_engine_text_not_500(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, _prefix_card, _key_card = _cards(guide)
    _answer(guide, first, "decline")
    key = _key(guide, second)
    root = parse(
        _post(guide, second, {"kind": "accept:stg_shop__customers", "key": key}, status=200)
    )
    (warning,) = page_body(root).all(has("class", "warning"))
    text = squash(warning.text())
    assert text.startswith("assemble.reuse.weekly.shop.customers offers no 'accept:")
    assert warning.all(has("data-engine"))
    # No kind at all is refused with the page's own words.
    root = parse(_post(guide, second, {"key": key}, status=200))
    assert _texts(root, "page.card.no_answer") == [copy.text("page.card.no_answer")]
    session = _work(guide).session
    assert session is not None
    assert "assemble.reuse.weekly.shop.customers" not in session.answers
    # The card offers one answer, so its Next is a link all the same.
    assert "href" in _next(root).attrs


def test_an_unoffered_answer_names_the_pasted_file_by_its_name_only(guide: Guide) -> None:
    """An old tab sends an answer that the MERGE card does not offer.

    The refusal names the statement by the file name that the person gave,
    not by the temporary folder that holds the paste.
    """
    _start(guide, MERGE, "orders")
    url = _cards(guide)[0]
    assert _key(guide, url) == "tier2.merge.orders.sql:0"
    root = parse(_post(guide, url, {"kind": "verify", "key": _key(guide, url)}, status=200))
    (warning,) = page_body(root).all(has("class", "warning"))
    assert squash(warning.text()).startswith(
        "tier2.merge.orders.sql:0 offers no 'verify' option in this conversion"
    )


def _html(guide: Guide, url: str) -> str:
    """The page at `url`, or the page that it sends the person to."""
    response = guide.client.get(url, follow_redirects=True)
    assert response.status_code == 200, url
    return response.get_data(as_text=True)


def _refusal_pages(guide: Guide) -> dict[str, str]:
    """Drive each refusal that the add job shows, and keep each page it shows.

    The paste page (no model, a statement that does not parse), the refused
    box of a sql page, and the engine refusals of a card: an option that
    the card does not offer, and columns for an option that names its own
    key. The pages of the MERGE work are kept too: their forms send the keys.
    """
    pages: dict[str, str] = {}
    guide.get(PASTE)
    for name, sql in {
        "no_model": "COPY shop.orders FROM 'orders.csv'\n",
        "no_parse": "SELECT cost FROM `p.d.billing` WHERE cost > 0\n",
        "system_only": "select version() from information_schema.tables;\n",
    }.items():
        pages[f"paste:{name}"] = _post(guide, PASTE, {"sql": sql, "name": name}, status=200)
    bad = GRANTED.replace("GRANT SELECT ON reports.secret", "SELEC garbage FROM")
    _start(guide, bad, "refused")
    pages["sql:refused"] = _html(guide, "/guide/add/sql?n=0")
    _start(guide, MERGE, "orders")
    merge = _cards(guide)[0]
    key = _key(guide, merge)
    pages["card:unoffered"] = _post(guide, merge, {"kind": "verify", "key": key}, status=200)
    pages["card:columns"] = _post(
        guide, merge, {"kind": "merge", "key": key, "typed:merge": "amount"}, status=200
    )
    for page, n in instances(_work(guide)):
        if page.repeat in ("card", "sql"):
            pages[f"{page.key}:{n}"] = _html(guide, f"/guide/add/{page.key}?n={n}")
    return pages


def test_no_refusal_of_the_add_job_names_the_temporary_paste_folder(guide: Guide) -> None:
    pages = _refusal_pages(guide)
    folder = str(_work(guide).sql_dir)
    engine = {
        name: _engine(parse(html))
        for name, html in pages.items()
        if name.startswith(("paste:", "sql:refused", "card:"))
    }
    # Each refusal shows the engine's words: the drive did not miss.
    assert all(engine.values()), [name for name, said in engine.items() if not said]
    assert any("orders.sql:0" in line for line in engine["card:unoffered"])
    assert any("orders.sql:0" in line for line in engine["card:columns"])
    leaks = [name for name, html in pages.items() if "dbtw-paste-" in html or folder in html]
    assert leaks == []


def test_card_is_locked_after_a_write(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, prefix_card, key_card = _cards(guide)
    for url, kind in (
        (first, "decline"),
        (second, "decline"),
        (prefix_card, "no_prefix"),
        (key_card, "key_unknown"),
    ):
        _answer(guide, url, kind)
    work = _work(guide)
    work.written.append("models/marts/marketing/weekly.sql")
    assert work.session is not None
    held = dict(work.session.answers)

    root = parse(_post(guide, key_card, {"kind": "key_yes:customer_id"}, status=200))
    assert _texts(root, "page.card.locked") == [copy.text("page.card.locked")]
    assert work.session.answers == held
    # Read only: no form, and Next is still a link.
    root = guide.get(first)
    assert _texts(root, "page.card.locked") == [copy.text("page.card.locked")]
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _next(root).attrs["href"] == second
    # The locked page names the answer once, and does not offer a change.
    assert _mark(root) == ("chosen", f"{copy.text('page.card.chosen')} {_label_of(root)}")
    assert _texts(root, "page.card.change") == []


def _label_of(root: El) -> str:
    """The label of the one answer with the class "chosen" (a read-only card)."""
    (item,) = page_body(root).all(lambda e: e.attrs.get("class") == "chosen")
    (label,) = item.all(lambda e: e.tag == "b")
    return squash(label.text())


def test_card_page_teaches_by_kind(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, prefix_card, key_card = _cards(guide)
    root = guide.get(first)
    assert [e.attrs["data-for"] for e in root.all(has("data-teach", "full"))] == ["reuse"]
    _answer(guide, first, "decline")
    # The second reuse card shows the reminder, not a second full box.
    root = guide.get(second)
    assert root.all(has("data-teach", "full")) == []
    assert [e.attrs["data-for"] for e in root.all(has("data-teach", "reminder"))] == ["reuse"]
    _answer(guide, second, "decline")
    # The prefix card (card_other) teaches no term.
    assert guide.get(prefix_card).all(has("data-teach", "full")) == []
    _answer(guide, prefix_card, "no_prefix")
    root = guide.get(key_card)
    assert [e.attrs["data-for"] for e in root.all(has("data-teach", "full"))] == ["primary key"]


@pytest.mark.parametrize("sql", [WEEKLY, PAID, MERGE], ids=["reuse", "copy_and_seed", "merge"])
def test_the_pages_of_real_work_keep_the_one_page_rule(guide: Guide, sql: str) -> None:
    _start(guide, sql, "work")
    shown = [page for page, _n in instances(_work(guide))]
    kinds = {page.key for page in shown}
    expected = {
        WEEKLY: {"card_reuse", "card_key"},
        PAID: {"card_clean_copy", "card_reuse", "card_key", "card_seed"},
        MERGE: {"card_incremental", "card_clean_copy", "card_reuse", "card_key"},
    }[sql]
    assert expected <= kinds
    assert check_instances(shown) == ()


def test_submitted_columns_keeps_order_and_drops_repeats() -> None:
    assert submitted_columns(["a", "b"], " c, a ,, b") == ("a", "b", "c")
    assert submitted_columns([], "") == ()
    assert submitted_columns([" "], " , ") == ()


# ---------------------------------------------------------------- the words


def test_sql_and_card_pages_say_only_copy_and_declared_terms(guide: Guide) -> None:
    """Every sentence is copy, a term, project data or engine prose (spec 16.1.4)."""
    marked = ("data-copy", "data-term", "data-project", "data-teach", "data-engine")
    pages: list[tuple[str, El]] = []
    _start(guide, DAILY, "nightly")
    pages += [("sql", guide.get("/guide/add/sql?n=0")), ("sql", guide.get("/guide/add/sql?n=1"))]
    _start(guide, PAID, "paid")
    first = _cards(guide)[0]
    pages.append(("card_clean_copy", guide.get(first)))
    _answer(guide, first, "accept")
    index = 0
    while index < len(_cards(guide)):
        url = _cards(guide)[index]
        index += 1
        pages.append((url.split("/")[-1].split("?")[0], guide.get(url)))
        # Keep each answer that the tool proposes.
        _answer(guide, url, _stands(guide.get(url)))
    pages.append(("sql", guide.get("/guide/add/sql?n=0")))
    _start(guide, WEEKLY, "weekly")
    one, two, prefix_card, key_card = _cards(guide)
    _answer(guide, one, "decline")
    refused = _post(guide, two, {"kind": "accept:x", "key": _key(guide, two)}, status=200)
    pages.append(("card_reuse", parse(refused)))
    moved = _post(guide, two, {"kind": "decline", "key": "assemble.key.other"}, status=200)
    pages.append(("card_reuse", parse(moved)))
    _answer(guide, two, "decline")
    pages.append(("card_other", guide.get(prefix_card)))
    _answer(guide, prefix_card, "no_prefix")
    pages.append(("card_key", guide.get(key_card)))
    _answer(guide, key_card, "key_unknown")
    _work(guide).written.append("models/marts/marketing/weekly.sql")
    pages.append(("card_key", guide.get(key_card)))
    pages.append(("card_key", parse(_post(guide, key_card, {"kind": "x"}, status=200))))
    skipped = ("data-teach", "data-project", "data-engine")
    for key, root in pages:
        page = DECLARED[key]
        for element in root.all(has("data-copy")):
            name = element.attrs["data-copy"]
            assert copy.pattern(name).fullmatch(squash(element.text())), (key, name)
        loose = squash(page_body(root).text(lambda e: any(m in e.attrs for m in marked)))
        assert not any(c.isalpha() for c in loose), (key, loose)
        # Each CAUTION line of the engine is in a boxed callout (`data-caution`).
        unboxed = page_body(root).text(lambda e: "data-caution" in e.attrs)
        assert "CAUTION" not in unboxed, (key, unboxed)
        for box in page_body(root).all(has("data-caution")):
            assert "warning" in box.attrs["class"].split(), (key, box.attrs)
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


# The CTE keeps only paid orders; stg_shop__orders keeps every order.
FILTERED = (
    "WITH o AS (SELECT customer_id, amount FROM shop.orders WHERE amount > 0)\n"
    "SELECT o.customer_id, sum(o.amount) AS total FROM o JOIN shop.customers c "
    "ON c.id = o.customer_id GROUP BY o.customer_id\n"
)


def test_reuse_card_shows_each_caution_in_its_own_box(guide: Guide) -> None:
    _start(guide, FILTERED, "paid_totals")
    keys = _card_keys(guide)
    url = _cards(guide)[keys.index("assemble.reuse.paid_totals.shop.orders")]
    root = guide.get(url)
    boxes = [squash(e.text()) for e in page_body(root).all(has("data-caution"))]
    assert boxes == [
        "CAUTION: Your step keeps only rows where amount > 0. stg_shop__orders keeps all of them."
    ]
    # The reason above the boxes holds no CAUTION line.
    reasons = [line for line in _engine(root) if "If you decline" in line]
    assert reasons and not any("CAUTION" in line for line in reasons)
    # Each box is the guide's boxed callout, as every warning of the guide.
    for box in page_body(root).all(has("data-caution")):
        assert "warning" in box.attrs["class"].split(), box.attrs


# ---------------------------------------------------------------- refused statements

# One model, and a GRANT on a table that the script does not make: the engine
# drops the GRANT.
GRANTED = WEEKLY.rstrip() + ";\nGRANT SELECT ON reports.secret TO analyst;\n"


def _refused(root: El) -> list[str]:
    """The engine reasons in the refused statements box of a sql page."""
    boxes = page_body(root).all(has("data-item", "refused"))
    return [squash(e.text()) for box in boxes for e in box.all(has("class", "reason"))]


def test_a_statement_that_no_model_uses_shows_on_the_first_sql_page(guide: Guide) -> None:
    _start(guide, GRANTED, "totals")
    root = guide.get("/guide/add/sql?n=0")
    assert _texts(root, "page.sql.refused") == [copy.text("page.sql.refused")]
    (reason,) = _refused(root)
    assert reason.startswith("dbt attaches grants to the config of a model.")
    assert "GRANT" in reason
    # Each reason is engine prose, as on the paste page (`_no_model`).
    (box,) = page_body(root).all(has("data-item", "refused"))
    assert all("data-engine" in e.attrs for e in box.all(has("class", "reason")))


def test_a_script_that_uses_each_statement_shows_no_refused_box(guide: Guide) -> None:
    _start(guide, DAILY, "nightly")
    for n in (0, 1):
        root = guide.get(f"/guide/add/sql?n={n}")
        assert _texts(root, "page.sql.refused") == []
        assert _refused(root) == []


def test_the_refused_box_stays_on_the_page_of_the_first_model_of_the_script(
    guide: Guide,
) -> None:
    """A model that an answer makes comes first: the box stays with the script's model."""
    _start(guide, PAID.rstrip() + ";\nGRANT SELECT ON reports.secret TO analyst;\n", "paid")
    assert _refused(guide.get("/guide/add/sql?n=0")) != []
    _answer(guide, _cards(guide)[0], "accept")
    session = _work(guide).session
    assert session is not None
    assert session.current().models[0].name == "stg_shop__refunds"
    root = guide.get("/guide/add/sql?n=1")
    assert _texts(root, "page.sql.from_answer") == [
        copy.text("page.sql.from_answer", model="stg_shop__refunds", folder="models/staging/shop")
    ]
    assert _refused(root) == []
    root = guide.get("/guide/add/sql?n=0")
    assert _texts(root, "page.sql.model") == [
        copy.text("page.sql.model", model="paid", folder="models/marts/marketing")
    ]
    assert len(_refused(root)) == 1


def test_a_statement_that_does_not_parse_shows_its_reason(guide: Guide) -> None:
    _start(guide, GRANTED.replace("GRANT SELECT ON reports.secret", "SELEC garbage FROM"), "t")
    (reason,) = _refused(guide.get("/guide/add/sql?n=0"))
    assert reason.startswith("This tool could not parse")


# ---------------------------------------------------------------- the answer that stands


def _radios(root: El) -> dict[str, bool]:
    """Each answer of a card page, and whether its radio is selected."""
    return {
        e.attrs["value"]: "checked" in e.attrs for e in page_body(root).all(has("name", "kind"))
    }


def _label(root: El, answer: str) -> str:
    """The label of the answer `answer` on a card page."""
    for item in page_body(root).all(has("data-item", "answer")):
        if item.all(has("value", answer)):
            (label,) = item.all(lambda e: e.tag == "b")
            return squash(label.text())
    raise AssertionError(answer)


def _mark(root: El) -> tuple[str, str]:
    """The one line that names the answer that the tool uses: its kind and its text."""
    (mark,) = page_body(root).all(has("data-mark"))
    return mark.attrs["data-mark"], squash(mark.text())


def test_a_card_with_no_answer_selects_nothing_and_names_what_stands(guide: Guide) -> None:
    """The heading asks "Is customer_id the key?". The tool does not propose
    "I do not know": it names it as the answer that stands until the person
    saves one (spec 14.3: the key is not confirmed until the person says so).

    The line names the answer, and it is not inside the list of answers.
    """
    _start(guide, WEEKLY, "weekly")
    first, second, prefix_card, key_card = _cards(guide)
    for url, stands in (
        (first, "decline"),
        (second, "decline"),
        (prefix_card, "no_prefix"),
        (key_card, "key_unknown"),
    ):
        root = guide.get(url)
        assert not any(_radios(root).values()), url
        said = f"{copy.text('page.card.stands')} {_label(root, stands)}"
        assert _mark(root) == ("stands", said), url
        for item in page_body(root).all(has("data-item", "answer")):
            assert item.all(has("data-mark")) == [], url
        # The person can change an answer until the first file is written.
        assert _texts(root, "page.card.change") == [copy.text("page.card.change")]
        _answer(guide, url, stands)
    # After the answer, the radio of the answer is selected, and the line names it.
    _answer(guide, key_card, "key_yes:customer_id")
    root = guide.get(key_card)
    assert [k for k, on in _radios(root).items() if on] == ["key_yes:customer_id"]
    said = f"{copy.text('page.card.chosen')} {_label(root, 'key_yes:customer_id')}"
    assert _mark(root) == ("chosen", said)


def test_saving_a_card_with_no_answer_selected_is_refused(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first = _cards(guide)[0]
    root = parse(_post(guide, first, {"key": _key(guide, first)}, status=200))
    assert _texts(root, "page.card.no_answer") == [copy.text("page.card.no_answer")]
    session = _work(guide).session
    assert session is not None and session.answers == {}


# ---------------------------------------------------------------- the counter and the rail


def _counter(root: El) -> tuple[str, str | None]:
    """The two parts of the page counter (spec 16.1.8): the rail step, and the
    place of the page in that step (None for a step of one page)."""
    (step,) = root.all(lambda e: e.attrs.get("data-copy", "").startswith("guide.step."))
    parts = root.all(lambda e: e.attrs.get("data-copy", "").startswith("guide.part."))
    assert len(parts) <= 1
    return squash(step.text()), squash(parts[0].text()) if parts else None


def _rail(root: El) -> list[str]:
    return [squash(e.text()).split(" ", 1)[1] for e in root.all(has("data-step"))]


def _rail_number(root: El) -> int:
    """The number that the rail shows next to the current step."""
    (current,) = root.all(lambda e: "data-step" in e.attrs and e.attrs["data-state"] == "current")
    return int(squash(current.text()).split(" ", 1)[0])


def test_the_counter_names_the_rail_step_and_the_place_in_it(guide: Guide) -> None:
    """The e2e script, walked by the guide's own redirects and Next links.

    The counter says the number of the rail step (the number that the rail
    shows) and, on a step of several pages, the place of the page in that
    step (spec 16.1.8). The sql pages and the cards are one step, counted
    in the order of the walk. The step total shows when no answer can add a
    step: the area page decides the close page, so steps 1 and 2 show none.
    The place in the step shows no total while a card has no answer, because
    an answer can add pages. The rail order does not change during the walk.
    """
    root = guide.get(PASTE)
    assert _counter(root) == (copy.text("guide.step.number", number="1"), None)
    url = _post(guide, PASTE, {"sql": SCRIPT, "name": "segment_totals"})
    # The area page can add a step (the close page): no step total yet.
    assert _counter(guide.get(url)) == (copy.text("guide.step.number", number="2"), None)
    _pick(guide, "models/marts/marketing", "Segment totals")
    url = _post(guide, BRANCH, {})
    seen: list[tuple[str, str | None]] = []
    rails: list[tuple[str, ...]] = []
    parts: dict[str, int] = {}
    while True:
        root = guide.get(url)
        rail = _rail(root)
        rails.append(tuple(rail))
        step, part = _counter(root)
        seen.append((step, part))
        number = _rail_number(root)
        assert step == copy.text("guide.step.position", number=str(number), total=str(len(rail)))
        # One page, one action (spec 16.1.2): one primary button on each page.
        assert len(primaries(root)) == 1, (url, primaries(root))
        unit = "file" if "/file_" in url else "model" if "/sql?" in url else "card"
        parts[unit] = parts.get(unit, 0) + 1
        if unit == "file":
            files = [p for p, _n in instances(_work(guide)) if p.repeat == "file"]
            assert part == copy.text("guide.part.file.position", number="1", total=str(len(files)))
            break
        # No total while a card has no answer.
        # One count for the sql pages and the cards: the place in the walk.
        place = str(sum(parts.values()))
        assert part == copy.text("guide.part.page.number", number=place), seen
        assert len(seen) < 30, seen
        if unit == "model":
            url = _next(root).attrs["href"]
            continue
        (key,) = page_body(root).all(has("name", "key"))
        kinds = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        chosen = [
            k
            for k in kinds
            if k in ("accept", "no_prefix") or k.startswith(("accept:", "key_yes:"))
        ]
        # A key card that proposes no key (the SQL and the team's tests show
        # none) is answered "I do not know".
        (kind,) = chosen or [k for k in kinds if k == "key_unknown"]
        url = _post(guide, url, {"key": key.attrs["value"], "kind": kind})
    assert parts["card"] > 1 and parts["model"] > 1, seen
    assert len(set(rails)) == 1, rails
    rail = list(rails[0])
    assert copy.text("page.sql_card.step") in rail
    assert copy.text("page.file.step") in rail
    assert copy.text("page.sql.title") not in rail
    assert copy.text("page.card_key.title") not in rail
    # The old page counter is gone: one system only.
    assert root.all(lambda e: e.attrs.get("data-copy", "").startswith("guide.page.")) == []


def test_the_place_in_a_step_shows_its_total_after_the_last_answer(guide: Guide) -> None:
    """The sql page and the four cards of WEEKLY are pages 1 to 5 of one step."""
    _start(guide, WEEKLY, "weekly")
    first, second, prefix_card, key_card = _cards(guide)
    root = guide.get(first)
    steps = str(len(_rail(root)))
    card_step = str(_rail_number(root))
    assert _counter(root) == (
        copy.text("guide.step.position", number=card_step, total=steps),
        copy.text("guide.part.page.number", number="2"),
    )
    _answer(guide, first, "decline")
    _answer(guide, second, "decline")
    _answer(guide, prefix_card, "no_prefix")
    root = guide.get(key_card)
    assert _counter(root)[1] == copy.text("guide.part.page.number", number="5")
    _answer(guide, key_card, "key_unknown")
    root = guide.get(key_card)
    assert _counter(root) == (
        copy.text("guide.step.position", number=card_step, total=steps),
        copy.text("guide.part.page.position", number="5", total="5"),
    )
    # The sql page is the first page of the same step, and shows its total too.
    assert _counter(guide.get("/guide/add/sql?n=0")) == (
        copy.text("guide.step.position", number=card_step, total=steps),
        copy.text("guide.part.page.position", number="1", total="5"),
    )
    # A step of one page has no place in it.
    assert _counter(guide.get(BRANCH)) == (
        copy.text("guide.step.position", number=str(int(card_step) - 1), total=steps),
        None,
    )
