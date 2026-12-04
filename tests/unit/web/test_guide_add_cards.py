"""Add pages 5 and 6: what your SQL does, and one page for each card.

Spec 16.2 "Add a new model" pages 5 and 6, 15.2.2, 15.2.3. Each test drives
the Flask app over a copy of `guide_shop`, as `test_guide_add_start` does:
paste, pick the area, start the branch (git runs for real), then the pages of
this task.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.web.test_guide_add_start import (
    _engine,
    _pick,
    _post,
    _texts,
    _work,
)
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
from werkzeug.datastructures import MultiDict

from dbtw.core import copy
from dbtw.core.guide import ADD_PAGES, check_instances
from dbtw.core.teach import GUIDE_TERMS, terms_in
from dbtw.web.guide_add import instances
from dbtw.web.guide_cards import after_answer, cards, submitted_columns

PASTE = "/guide/add/paste"
BRANCH = "/guide/add/branch"
DECLARED = {page.key: page for page in ADD_PAGES}

# One model. Two reuse cards (stg_shop__orders can be reused; the reuse of
# stg_shop__customers offers only "decline"), then the key card.
WEEKLY = (
    "SELECT o.customer_id, sum(o.amount) AS total FROM shop.orders o\n"
    "JOIN shop.customers c ON c.id = o.customer_id GROUP BY o.customer_id\n"
)
# One model. A clean copy of shop.refunds, whose CTE holds a list that can be
# a seed; the reuse of stg_shop__orders; the key card; the seed card.
PAID = (
    "CREATE TABLE paid AS WITH x AS (SELECT id, CASE kind WHEN 1 THEN 'one' "
    "WHEN 2 THEN 'two' WHEN 3 THEN 'three' WHEN 4 THEN 'four' WHEN 5 THEN 'five' END "
    "AS kind_name FROM shop.refunds) SELECT o.id, x.kind_name FROM shop.orders AS o "
    "JOIN x ON x.id = o.id\n"
)
# Two models: order_log (a MERGE: an incremental model) and totals.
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
    """The URL of each card instance, in card order (`n`), as `_card_keys`.

    The page list holds the cards in the order of the walk
    (`guide_cards.walk`), which can differ from card order.
    """
    found = [(n, page.key) for page, n in instances(_work(guide)) if page.repeat == "card"]
    return [f"/guide/add/{key}?n={n}" for n, key in sorted(found)]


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
    return _card_keys(guide)[int(url.rsplit("n=", 1)[1])]


def _answer(guide: Guide, url: str, kind: str, **more: str) -> str:
    return _post(guide, url, {"kind": kind, "key": _key(guide, url), **more})


# ---------------------------------------------------------------- page 5


def test_sql_page_lists_steps_and_non_select_statements(guide: Guide) -> None:
    _start(guide, DAILY, "nightly", read=False)
    root = guide.get("/guide/add/sql?n=0")
    assert _texts(root, "page.sql.model") == [
        copy.text("page.sql.model", model="stg_daily", folder="models/staging/shop")
    ]
    assert _texts(root, "page.sql.setting") == [copy.text("page.sql.setting", setting="table")]
    # stg_daily reads one table only: it is a clean copy itself, with no step.
    assert _texts(root, "page.sql.no_steps") == [copy.text("page.sql.no_steps")]
    shown = [squash(e.text()) for e in page_body(root).all(has("data-project", "sql"))]
    assert shown[0].startswith("TRUNCATE TABLE daily")
    assert any(s.startswith("INSERT INTO daily") for s in shown)
    engine = _engine(root)
    assert any(line.startswith("TRUNCATE + INSERT INTO daily became one model") for line in engine)
    # A read-only page: no form, and Next is a link.
    assert page_body(root).all(lambda e: e.tag == "form") == []
    assert _next(root).attrs["href"] == "/guide/add/sql?n=1"

    root = guide.get("/guide/add/sql?n=1")
    assert _texts(root, "page.sql.model") == [
        copy.text("page.sql.model", model="big", folder="models/marts/marketing")
    ]
    assert _texts(root, "page.sql.setting.default") == [copy.text("page.sql.setting.default")]
    (step,) = page_body(root).all(has("data-item", "step"))
    names = [squash(e.text()) for e in step.all(has("data-project", "name"))]
    assert names == ["c", "shop.customers"]
    assert squash(step.text()).endswith(
        "big reads the raw table shop.customers directly in its main SELECT, not in a CTE."
    )
    (statement,) = page_body(root).all(has("data-item", "statement"))
    assert squash(statement.text()).startswith("CREATE TABLE big AS")
    assert "created model big" in squash(statement.text())
    # Both sql pages opened: Next on the first one goes past the second one.
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == _cards(guide)[0]


def test_sql_page_of_a_model_from_an_answer_says_so(guide: Guide) -> None:
    _start(guide, PAID, "paid")
    url = _cards(guide)[0]
    assert _card_keys(guide)[0] == "assemble.clean_copy.paid.shop.refunds"
    _answer(guide, url, "accept")
    root = guide.get("/guide/add/sql?n=0")
    assert _texts(root, "page.sql.model") == [
        copy.text("page.sql.model", model="stg_shop__refunds", folder="models/staging/shop")
    ]
    assert _texts(root, "page.sql.from_answer") == [copy.text("page.sql.from_answer")]
    assert page_body(root).all(has("data-item", "step")) == []
    # paid has its own page, with the step that reads shop.orders.
    root = guide.get("/guide/add/sql?n=1")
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
    assert [k.split(".")[1] for k in keys] == ["merge", "clean_copy", "reuse", "key", "key"]
    urls = _cards(guide)
    assert urls[0].startswith("/guide/add/card_incremental?n=0")
    # Each card page names its own model.
    models: list[str] = []
    for index, url in enumerate(urls):
        root = guide.get(url)
        (said,) = page_body(root).all(has("data-copy", "page.card.model"))
        models.append(squash(said.text()))
        # Next is locked until the card has an answer.
        assert "href" not in _next(root).attrs, url
        choices = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        chosen = _stands(root)
        assert chosen in choices
        nxt = _answer(guide, url, "decline" if "decline" in choices else chosen)
        if index + 1 < len(urls):
            assert nxt == urls[index + 1]
        assert "href" in _next(guide.get(url)).attrs
    assert models == [
        copy.text("page.card.model", model=m)
        for m in ("order_log", "order_log", "order_log", "order_log", "totals")
    ]
    assert set(work.session.answers) == set(keys)


def test_next_is_locked_until_the_card_has_an_answer(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, key_card = _cards(guide)
    root = guide.get(first)
    link = _next(root)
    assert "href" not in link.attrs and link.attrs["aria-disabled"] == "true"
    assert _texts(root, "page.card.next_locked") == [copy.text("page.card.next_locked")]
    # The rail: each step after this card is locked.
    states = {
        squash(e.text()).split(" ", 1)[1]: e.attrs["data-state"] for e in root.all(has("data-step"))
    }
    # All the cards are one step of the rail (spec 16.1.8).
    assert states[copy.text("page.card.step")] == "current"
    assert copy.text("page.card_key.title") not in states
    assert states[copy.text("page.area.title")] == "locked"
    # No later page opens, by GET or POST: each one goes to the first open card.
    for url in (second, key_card, "/guide/add/area", "/guide/add/look"):
        response = guide.client.get(url)
        assert (response.status_code, response.headers["Location"]) == (303, first), url
    response = guide.client.post(key_card, data={"kind": "key_unknown"})
    assert (response.status_code, response.headers["Location"]) == (303, first)
    session = _work(guide).session
    assert session is not None and session.answers == {}
    # An earlier page still opens.
    assert guide.client.get("/guide/add/sql?n=0").status_code == 200

    assert _answer(guide, first, "decline") == second
    assert _next(guide.get(first)).attrs["href"] == second
    assert guide.client.get(second).status_code == 200
    # The key card is still locked: the second card has no answer.
    assert guide.client.get(key_card).headers["Location"] == second


def test_key_card_takes_ticked_and_typed_columns(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, key_card = _cards(guide)
    _answer(guide, first, "decline")
    _answer(guide, second, "decline")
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
        "assemble.key.paid",
        "assemble.seed.paid.kind_name",
    ]
    # Accept the clean copy: the list of the CTE goes with it, so the seed
    # card of paid goes away, and the clean copy gets its own model and two
    # cards. The guide goes to the sql page of the new model, and its Next
    # goes to the first card with no answer.
    landed = _answer(guide, _cards(guide)[0], "accept")
    assert landed == "/guide/add/sql?n=0"
    landed = _next(guide.get(landed)).attrs["href"]
    after = _card_keys(guide)
    assert "assemble.seed.paid.kind_name" not in after
    assert after == [
        "assemble.key.stg_shop__refunds",
        "assemble.seed.stg_shop__refunds.kind_name",
        *before[:3],
    ]
    assert landed == _cards(guide)[0] == "/guide/add/card_key?n=0"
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


def test_an_old_card_page_cannot_answer_the_card_that_took_its_place(guide: Guide) -> None:
    """Two tabs: tab B adds a card before the card that tab A shows."""
    _start(guide, MERGE, "orders")
    _answer_all(guide)
    old_url = _cards(guide)[4]
    assert old_url == "/guide/add/card_key?n=4"
    # Tab A shows the key card of totals, and its form names that card.
    root = guide.get(old_url)
    hidden = [(e.attrs["type"], e.attrs["value"]) for e in page_body(root).all(has("name", "key"))]
    assert hidden == [("hidden", "assemble.key.totals")]
    # Tab B accepts the clean copy and answers its new key card.
    _answer(guide, _cards(guide)[1], "accept")
    assert _card_keys(guide)[0] == "assemble.key.stg_shop__payments"
    _answer(guide, _cards(guide)[0], "key_unknown")
    assert _card_keys(guide)[4] == "assemble.key.order_log"
    session = _work(guide).session
    assert session is not None
    held = dict(session.answers)
    # Tab A sends its answer for totals to n=4, where order_log is now.
    sent = {"kind": "key_yes:order_id", "key": "assemble.key.totals"}
    root = parse(_post(guide, old_url, sent, status=200))
    assert _texts(root, "page.card.moved") == [copy.text("page.card.moved")]
    assert session.answers == held
    # The page shows the card that is at n=4 now, with its own key.
    hidden = [e.attrs["value"] for e in page_body(root).all(has("name", "key"))]
    assert hidden == ["assemble.key.order_log"]
    assert _texts(root, "page.card.model") == [copy.text("page.card.model", model="order_log")]
    # A form with no key is refused in the same way.
    root = parse(_post(guide, old_url, {"kind": "key_unknown"}, status=200))
    assert _texts(root, "page.card.moved") == [copy.text("page.card.moved")]
    assert session.answers == held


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
        "assemble.key.paid",
    ]
    # The person goes back and declines the clean copy: its model, its sql
    # page and its two cards go away, all before the answered card. The seed
    # card of paid comes back with no answer. The guide goes past the
    # answered reuse and key cards to it.
    landed = _answer(guide, _cards(guide)[2], "decline")
    assert _card_keys(guide) == [
        "assemble.clean_copy.paid.shop.refunds",
        "assemble.reuse.paid.shop.orders",
        "assemble.key.paid",
        "assemble.seed.paid.kind_name",
    ]
    assert landed == _cards(guide)[3] == "/guide/add/card_seed?n=3"


def test_after_an_answer_the_guide_goes_to_the_first_page_not_seen(guide: Guide) -> None:
    """The first card with no answer, else the first file page: never an answered card."""
    _start(guide, WEEKLY, "weekly")
    guide.get("/guide/add/sql?n=0")
    work = _work(guide)
    shown = instances(work)
    assert after_answer(work, shown) == shown.index((DECLARED["card_reuse"], 0))
    assert _answer(guide, _cards(guide)[0], "decline") == _cards(guide)[1]
    assert _answer(guide, _cards(guide)[1], "decline") == _cards(guide)[2]
    # Back on card 0, a new answer: card 1 has its answer, so the guide goes
    # past it to the key card.
    assert _answer(guide, _cards(guide)[0], "decline") == _cards(guide)[2]
    shown = instances(work)
    assert after_answer(work, shown) == shown.index((DECLARED["card_key"], 2))
    _answer(guide, _cards(guide)[2], "key_unknown")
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


def _walk(guide: Guide, url: str) -> list[str]:
    """Follow the guide from `url`: answer each card, click Next on each other page.

    Each card gets "accept" (or "Use <model>"), the key "Yes", or "I do not
    know" on a key card with no proposal. Stop at the
    first file page. Returns each URL in the order the person sees it, and the
    model of each sql page after its URL.
    """
    seen: list[str] = []
    while "/file_" not in url:
        assert len(seen) < 30, seen
        root = guide.get(url)
        if "/sql?" in url:
            (model,) = page_body(root).all(has("data-copy", "page.sql.model"))
            seen.append(f"{url} {squash(model.text()).split()[5]}")
            url = _next(root).attrs["href"]
            continue
        seen.append(url)
        (key,) = page_body(root).all(has("name", "key"))
        session = _work(guide).session
        assert session is not None
        assert key.attrs["value"] not in session.answers, ("an answered card", seen)
        kinds = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        chosen = [k for k in kinds if k == "accept" or k.startswith(("accept:", "key_yes:"))]
        # A key card that proposes no key (the SQL and the team's tests show
        # none) is answered "I do not know".
        (kind,) = chosen or [k for k in kinds if k == "key_unknown"]
        url = _post(guide, url, {"key": key.attrs["value"], "kind": kind})
    return [*seen, url]


def test_an_answer_that_makes_a_model_shows_its_sql_page_then_the_next_open_card(
    guide: Guide,
) -> None:
    """The e2e script: accepting the clean copy makes stg_order_items before the card.

    The guide sends the person to the sql page of the new model, then to the
    key card of that model, then past the answered clean copy card. Each page
    shows once.
    """
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": SCRIPT, "name": "segment_totals"})
    _pick(guide, "models/marts/marketing", "Segment totals")
    url = _post(guide, BRANCH, {})
    assert _walk(guide, url) == [
        "/guide/add/sql?n=0 segment_totals",
        "/guide/add/card_clean_copy?n=0",
        "/guide/add/sql?n=0 stg_shop__order_items",
        "/guide/add/card_key?n=0",
        "/guide/add/card_reuse?n=2",
        "/guide/add/card_key?n=3",
        "/guide/add/card_seed?n=4",
        "/guide/add/file_sources?n=0",
    ]
    work = _work(guide)
    assert [d.key.split(".")[1] for d in cards(work)] == [
        "key",
        "clean_copy",
        "reuse",
        "key",
        "seed",
    ]
    assert [name for kind, name in work.seen if kind == "sql"] == [
        "segment_totals",
        "stg_shop__order_items",
    ]


def test_next_on_a_sql_page_goes_to_the_first_page_not_seen(guide: Guide) -> None:
    """Back on a sql page after the cards: Next goes to the open card, not card 0."""
    _start(guide, WEEKLY, "weekly")
    guide.get("/guide/add/sql?n=0")
    first, second, key_card = _cards(guide)
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == first
    _answer(guide, first, "decline")
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == second
    _answer(guide, second, "decline")
    assert _next(guide.get("/guide/add/sql?n=0")).attrs["href"] == key_card


def test_unoffered_answer_shows_the_engine_text_not_500(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, _key_card = _cards(guide)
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
    assert "href" not in _next(root).attrs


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
    first, second, key_card = _cards(guide)
    for url in (first, second, key_card):
        _answer(guide, url, "decline" if url != key_card else "key_unknown")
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


def test_card_page_teaches_by_kind(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, key_card = _cards(guide)
    root = guide.get(first)
    assert [e.attrs["data-for"] for e in root.all(has("data-teach", "full"))] == ["reuse"]
    _answer(guide, first, "decline")
    # The second reuse card shows the reminder, not a second full box.
    root = guide.get(second)
    assert root.all(has("data-teach", "full")) == []
    assert [e.attrs["data-for"] for e in root.all(has("data-teach", "reminder"))] == ["reuse"]
    _answer(guide, second, "decline")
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
    one, two, key_card = _cards(guide)
    _answer(guide, one, "decline")
    refused = _post(guide, two, {"kind": "accept:x", "key": _key(guide, two)}, status=200)
    pages.append(("card_reuse", parse(refused)))
    moved = _post(guide, two, {"kind": "decline", "key": "assemble.key.other"}, status=200)
    pages.append(("card_reuse", parse(moved)))
    _answer(guide, two, "decline")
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
    root = guide.get("/guide/add/sql?n=0")
    assert _texts(root, "page.sql.from_answer") == [copy.text("page.sql.from_answer")]
    assert _refused(root) == []
    root = guide.get("/guide/add/sql?n=1")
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


def _marked(root: El) -> list[tuple[str, str]]:
    """(answer, copy key) of each answer that has a mark under it."""
    marks: list[tuple[str, str]] = []
    for item in page_body(root).all(has("data-item", "answer")):
        (radio,) = item.all(has("name", "kind")) or [None]
        for mark in item.all(has("class", "mark")):
            (said,) = mark.all(has("data-copy"))
            value = radio.attrs["value"] if radio is not None else ""
            marks.append((value, said.attrs["data-copy"]))
    return marks


def test_a_card_with_no_answer_selects_nothing_and_names_what_stands(guide: Guide) -> None:
    """The heading asks "Is customer_id the key?". The tool does not propose
    "I do not know": it names it as the answer that stands until the person
    saves one (spec 14.3: the key is not confirmed until the person says so)."""
    _start(guide, WEEKLY, "weekly")
    first, second, key_card = _cards(guide)
    for url, stands in ((first, "decline"), (second, "decline")):
        root = guide.get(url)
        assert not any(_radios(root).values()), url
        assert _marked(root) == [(stands, "page.card.stands")]
        _answer(guide, url, stands)
    root = guide.get(key_card)
    assert not any(_radios(root).values())
    assert _marked(root) == [("key_unknown", "page.card.stands")]
    # After the answer, the radio of the answer is selected, and the mark says so.
    _answer(guide, key_card, "key_yes:customer_id")
    root = guide.get(key_card)
    assert [k for k, on in _radios(root).items() if on] == ["key_yes:customer_id"]
    assert _marked(root) == [("key_yes:customer_id", "page.card.chosen")]


def test_saving_a_card_with_no_answer_selected_is_refused(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first = _cards(guide)[0]
    root = parse(_post(guide, first, {"key": _key(guide, first)}, status=200))
    assert _texts(root, "page.card.no_answer") == [copy.text("page.card.no_answer")]
    session = _work(guide).session
    assert session is not None and session.answers == {}


# ---------------------------------------------------------------- the counter and the rail


def _kicker(root: El) -> str:
    (said,) = root.all(lambda e: e.attrs.get("data-copy", "").startswith("guide.page."))
    return squash(said.text())


def _rail(root: El) -> list[str]:
    return [squash(e.text()).split(" ", 1)[1] for e in root.all(has("data-step"))]


def test_the_counter_goes_up_by_one_and_the_rail_keeps_its_order(guide: Guide) -> None:
    """The e2e script, walked by the guide's own redirects and Next links.

    Each page has its own number when the person opens it, and the number
    goes up by one on each page. The page shows no total while a card has no
    answer, because an answer can add pages. The rail shows one step for all
    the cards and one step for all the files (spec 16.1.8), so its order does
    not change during the walk.
    """
    guide.get(PASTE)
    _post(guide, PASTE, {"sql": SCRIPT, "name": "segment_totals"})
    _pick(guide, "models/marts/marketing", "Segment totals")
    url = _post(guide, BRANCH, {})
    kickers: list[str] = []
    rails: list[tuple[str, ...]] = []
    while True:
        root = guide.get(url)
        kickers.append(_kicker(root))
        rails.append(tuple(_rail(root)))
        if "/file_" in url:
            break
        assert len(kickers) < 30, kickers
        if "/sql?" in url:
            url = _next(root).attrs["href"]
            continue
        (key,) = page_body(root).all(has("name", "key"))
        kinds = [e.attrs["value"] for e in page_body(root).all(has("name", "kind"))]
        chosen = [k for k in kinds if k == "accept" or k.startswith(("accept:", "key_yes:"))]
        # A key card that proposes no key (the SQL and the team's tests show
        # none) is answered "I do not know".
        (kind,) = chosen or [k for k in kinds if k == "key_unknown"]
        url = _post(guide, url, {"key": key.attrs["value"], "kind": kind})
    numbers = [int(k.split()[1]) for k in kickers]
    # Paste, area and branch come before the first sql page.
    assert numbers == list(range(4, 4 + len(kickers))), kickers
    # No total while a card has no answer. The file page comes after the last
    # answer: it shows the total.
    assert all(
        k == copy.text("guide.page.number", number=str(n))
        for k, n in zip(kickers[:-1], numbers[:-1], strict=True)
    ), kickers
    total = str(len(instances(_work(guide))))
    assert kickers[-1] == copy.text("guide.page.position", number=str(numbers[-1]), total=total)
    assert len(set(rails)) == 1, rails
    rail = rails[0]
    assert copy.text("page.card.step") in rail
    assert copy.text("page.file.step") in rail
    assert rail.index(copy.text("page.sql.title")) < rail.index(copy.text("page.card.step"))
    assert copy.text("page.card_key.title") not in rail


def test_no_total_shows_while_a_card_has_no_answer(guide: Guide) -> None:
    _start(guide, WEEKLY, "weekly")
    first, second, key_card = _cards(guide)
    shown = instances(_work(guide))
    at = shown.index((DECLARED["card_reuse"], 0))
    root = guide.get(first)
    assert _kicker(root) == copy.text("guide.page.number", number=str(at + 1))
    _answer(guide, first, "decline")
    _answer(guide, second, "decline")
    root = guide.get(key_card)
    assert _kicker(root) == copy.text("guide.page.number", number=str(at + 3))
    _answer(guide, key_card, "key_unknown")
    total = str(len(instances(_work(guide))))
    root = guide.get(key_card)
    assert _kicker(root) == copy.text("guide.page.position", number=str(at + 3), total=total)
    # An earlier page shows the total too.
    assert _kicker(guide.get("/guide/add/sql?n=0")) == copy.text(
        "guide.page.position", number=str(at), total=total
    )
