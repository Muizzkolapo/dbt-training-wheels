"""The add job follows the team's own conventions (persona round after S4).

The script of the add job e2e test (`SCRIPT`), on `guide_shop`, with each
card accepted. The tour taught the person the team's folders, prefixes and
rules. The engine must follow them. No dbt run: the dbt part is in
`tests/e2e/test_add_job_real_dbt.py`.
"""

from __future__ import annotations

from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.assemble.helpers import convert

from dbtw.core.assemble import ProjectChange
from dbtw.core.passes import Answer, Decision, answer_for


def _accepted(
    answers_for_keys: dict[str, str] | None = None,
    descriptions: dict[str, str] | None = None,
) -> ProjectChange:
    """SCRIPT with each card accepted, and each key card answered as `answers_for_keys` says.

    `answers_for_keys` maps a model to the answer id of its key card, or to
    `key_change:<col>,<col>` for "Change it" with those columns. A key card
    that it does not name stays unanswered.
    """
    chosen = answers_for_keys or {}
    answers: dict[str, Answer] = {}
    for _ in range(10):
        change = convert(SCRIPT, project="guide_shop", answers=answers, descriptions=descriptions)
        new: dict[str, Answer] = {}
        for card in change.decisions:
            if card.tier != 2 or not card.question or card.key in answers:
                continue
            ids = [o.answer_id for o in card.options]
            if card.key.startswith("assemble.key."):
                wanted = chosen.get(card.key.removeprefix("assemble.key."))
            else:
                wanted = next((i for i in ids if i == "accept" or i.startswith("accept:")), None)
            if wanted is not None and wanted.startswith("key_change:"):
                columns = tuple(wanted.removeprefix("key_change:").split(","))
                new[card.key] = answer_for(card, "key_change", columns)
            elif wanted is not None:
                new[card.key] = answer_for(card, wanted)
        if not new:
            return change
        answers.update(new)
    raise AssertionError("the cards did not settle")


def _key_card(change: ProjectChange, model: str) -> Decision:
    (card,) = [d for d in change.decisions if d.key == f"assemble.key.{model}"]
    return card


# Finding 4 (5 of 5): the key of a clean copy of order items -------------------


def test_the_clean_copy_of_order_items_proposes_no_key() -> None:
    """One order has many items, so order_id is not the key of order items.
    The SELECT has no GROUP BY, and the team tests no key of the raw table."""
    change = _accepted()
    clean_copy = next(m for m in change.models if m.name != "segment_totals")
    card = _key_card(change, clean_copy.name)
    assert card.question == f"Which columns make one row of {clean_copy.name} unique?"
    assert "key_yes" not in [o.kind for o in card.options]
    # The end model groups by its key, so its card proposes the GROUP BY columns.
    assert _key_card(change, "segment_totals").question == "Is customer_id, segment the key?"


# Finding 12 (3 of 5): the name of the clean copy follows the team -------------


def test_the_clean_copy_is_named_like_the_team_clean_ups_of_its_source() -> None:
    """The team names its clean-ups of `shop` stg_shop__<table>."""
    change = _accepted()
    assert sorted(m.name for m in change.models) == ["segment_totals", "stg_shop__order_items"]


def test_a_clean_copy_of_a_new_source_takes_the_team_prefix_and_separator() -> None:
    """No team model cleans `billing`. The team names clean-ups
    <prefix><source>__<table>, so the new one is stg_billing__invoices."""
    sql = (
        "CREATE TABLE invoice_totals AS "
        "WITH i AS (SELECT customer_id, total FROM billing.invoices) "
        "SELECT o.customer_id, SUM(i.total) AS total FROM shop.orders AS o "
        "JOIN i ON i.customer_id = o.customer_id GROUP BY o.customer_id;\n"
    )
    first = convert(sql, project="guide_shop")
    (card,) = [d for d in first.decisions if d.key.startswith("assemble.clean_copy.")]
    change = convert(sql, project="guide_shop", answers={card.key: answer_for(card, "accept")})
    (copy_model,) = [m for m in change.models if m.name != "invoice_totals"]
    assert copy_model.name == "stg_billing__invoices"
    assert copy_model.path == "models/staging/billing/stg_billing__invoices.sql"


def test_a_team_that_names_clean_ups_after_the_table_only_keeps_the_folder_prefix() -> None:
    """jaffle_shop names its clean-ups stg_<table>: no source in the name."""
    sql = (
        "CREATE TABLE paid AS WITH p AS (SELECT order_id, paid FROM raw.refunds) "
        "SELECT o.id, p.paid FROM raw.orders AS o JOIN p ON p.order_id = o.id;\n"
    )
    first = convert(sql)
    (card,) = [d for d in first.decisions if d.key.startswith("assemble.clean_copy.")]
    change = convert(sql, answers={card.key: answer_for(card, "accept")})
    assert sorted(m.name for m in change.models) == ["paid", "stg_refunds"]


# Finding 5 (5 of 5): the area is the folder where the team keeps end models ----


def test_the_end_model_goes_where_the_team_keeps_its_end_models() -> None:
    change = _accepted()
    (end,) = [m for m in change.models if m.name == "segment_totals"]
    assert end.path == "models/marts/marketing/segment_totals.sql"


def test_the_team_folders_are_the_folders_that_hold_the_end_models() -> None:
    """The area page and the tour read these folders (`folder_kinds`)."""
    from tests.contexts import MANIFESTS, PROJECTS

    from dbtw.core.context.from_map import folder_kinds
    from dbtw.core.projectmap import load_map

    project_map = load_map(PROJECTS / "guide_shop", MANIFESTS / "guide_shop.json")
    assert folder_kinds(project_map) == {
        "models/marts/marketing": "end",
        "models/staging": "clean_up",
    }


# Finding 15 (2 of 5): the new sources file does not declare shop again ---------


def test_the_sources_file_adds_only_the_new_table_and_names_the_team_file(tmp_path) -> None:
    import yaml
    from tests.contexts import committed_context

    from dbtw.core.emit import emit

    change = _accepted()
    out = tmp_path / "out"
    emit(change, committed_context("guide_shop"), out, remember=False)
    text = (out / "models/staging/shop/sources.yml").read_text(encoding="utf-8")
    assert text.startswith(
        "# The team declares the source shop in models/staging/shop/_shop__sources.yml.\n"
    )
    # Only the table that the team does not declare: dbt refuses a table that
    # two files declare.
    (source,) = yaml.safe_load(text)["sources"]
    assert source["name"] == "shop"
    assert source["tables"] == [{"name": "order_items"}]


# Finding 9 (4 of 5): each new file has a description (team rule 1) -------------

_KEYS = {
    "segment_totals": "key_yes:customer_id,segment",
    "stg_shop__order_items": "key_change:order_id,sku",
}


def test_each_new_model_and_seed_has_a_description_of_facts_the_tool_knows() -> None:
    change = _accepted(_KEYS)
    described = {d.model: d.text for d in change.descriptions}
    assert described == {
        "stg_shop__order_items": (
            "A clean copy of the raw table shop.order_items. One row for each order_id, sku."
        ),
        "segment_totals": "One row for each customer_id, segment.",
    }
    (seed,) = change.seeds
    assert seed.description == "The fixed list segments from the SQL of segment_totals."


def test_a_model_whose_key_nobody_confirmed_gets_no_invented_description() -> None:
    """The tool does not know what segment_totals is for, nor its grain."""
    change = _accepted({"stg_shop__order_items": "key_unknown"})
    described = {d.model: d.text for d in change.descriptions}
    assert described == {
        "stg_shop__order_items": "A clean copy of the raw table shop.order_items.",
    }


def test_the_words_of_the_person_replace_the_facts() -> None:
    change = _accepted(_KEYS, descriptions={"segment_totals": "Order totals for each segment."})
    described = {d.model: d.text for d in change.descriptions}
    assert described["segment_totals"] == "Order totals for each segment."
    assert described["stg_shop__order_items"].startswith("A clean copy of the raw table")
