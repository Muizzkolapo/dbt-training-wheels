"""The name prefix of a new model, from the folder it goes in (spec 6.6.4).

A folder whose models all use one prefix gives that prefix to the new model,
and asks nothing. A folder whose models use several prefixes (`fct_` and
`dim_` in `models/marts/marketing`) cannot say which one the new model takes,
and nothing in the spec maps a SQL shape to `fct_` or `dim_`. So the engine
asks, with one answer for each prefix of the folder and one for no prefix,
and proposes none (persona round 3, finding T5). The answer renames the model
and its files.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from tests.contexts import committed_context, context_of, edited_map
from tests.e2e.test_break_down_real_dbt import SCRIPT
from tests.unit.assemble.helpers import convert
from tests.unit.test_ste_wording import _decision_texts, findings, question_findings

from dbtw.core.assemble import ProjectChange
from dbtw.core.context import ProjectContext
from dbtw.core.emit import emit
from dbtw.core.passes import Decision, answer_for

END_MODEL = (
    "CREATE TABLE segment_totals AS SELECT c.segment, COUNT(*) AS n "
    "FROM stg_shop__customers c JOIN stg_shop__orders o ON o.customer_id = c.id "
    "GROUP BY c.segment;\n"
)


def _shop(tmp_path: Path, marts: list[str]) -> ProjectContext:
    """A project with two clean-up models and the end models `marts` in models/marts/marketing."""
    (tmp_path / "dbt_project.yml").write_text("name: shop\nconfig-version: 2\n")
    files = [
        "models/staging/shop/stg_shop__orders.sql",
        "models/staging/shop/stg_shop__customers.sql",
        *(f"models/marts/marketing/{name}.sql" for name in marts),
    ]
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("select 1 as id")
    reads: dict[str, list[str]] = {
        "stg_shop__orders": ["shop.orders"],
        "stg_shop__customers": ["shop.customers"],
    }
    for name in marts:
        reads[name] = ["stg_shop__orders", "stg_shop__customers"]
    manifest = edited_map(
        tmp_path,
        "no_conventions",
        models={path: None for path in files},
        sources=[
            ("models/staging/shop/_shop__sources.yml", "shop", "orders"),
            ("models/staging/shop/_shop__sources.yml", "shop", "customers"),
        ],
        reads=reads,
    )
    return context_of(tmp_path, manifest)


def _questions(change: ProjectChange) -> list[Decision]:
    return [d for d in change.decisions if d.key.startswith("assemble.prefix.")]


def _key_card(change: ProjectChange) -> Decision:
    (card,) = [d for d in change.decisions if d.key == "assemble.key.segment_totals"]
    return card


def test_a_folder_with_one_prefix_gives_it_to_the_end_model_and_asks_nothing(
    tmp_path: Path,
) -> None:
    change = convert(END_MODEL, context=_shop(tmp_path, ["fct_orders", "fct_returns"]))

    (model,) = change.models
    assert model.name == "fct_segment_totals"
    assert model.path == "models/marts/marketing/fct_segment_totals.sql"
    assert _questions(change) == []
    # The key card follows the model to its new name.
    assert _key_card(change).model == "fct_segment_totals"


def test_a_folder_with_several_prefixes_asks_which_one_and_proposes_none() -> None:
    """guide_shop: models/marts/marketing holds dim_customers and fct_orders."""
    change = convert(SCRIPT, project="guide_shop")

    (question,) = _questions(change)
    assert question.key == "assemble.prefix.segment_totals"
    assert question.tier == 2
    assert question.model == "segment_totals"
    # The card names no model: a prefix answer renames it (persona round 4, U4).
    assert question.question == "Which name prefix does the model take?"
    assert [o.answer_id for o in question.options] == ["prefix:dim_", "prefix:fct_", "no_prefix"]
    assert [o.label for o in question.options] == [
        "name it dim_segment_totals",
        "name it fct_segment_totals",
        "keep the name segment_totals",
    ]
    assert "dim_ in dim_customers, and fct_ in fct_orders" in question.reason, question.reason
    assert "proposes no prefix" in question.reason, question.reason
    # Persona round 4, U5: the usual meaning of each prefix, and that the team
    # can use them in another way. The models above let the person compare.
    for text in (question.reason, question.plain_reason):
        assert (
            "Usually, dim_ starts the name of a table of things, with one row for each "
            "customer or product." in text
        ), text
        assert (
            "Usually, fct_ starts the name of a table of events or measures, with one row for "
            "each order or payment." in text
        ), text
        assert "Your team can use these prefixes in another way." in text, text
    assert "segment_totals" not in question.reason + question.plain_reason
    # Until an answer comes, the model keeps the name of the script.
    assert question.chosen == "keep the name segment_totals"
    assert [m.name for m in change.models] == ["segment_totals"]


@pytest.mark.parametrize("prefix", ["fct_", "dim_"])
def test_the_answer_renames_the_model_and_its_files(prefix: str, tmp_path: Path) -> None:
    pristine = convert(SCRIPT, project="guide_shop")
    (question,) = _questions(pristine)
    key = _key_card(pristine)

    change = convert(
        SCRIPT,
        project="guide_shop",
        answers={
            question.key: answer_for(question, f"prefix:{prefix}"),
            key.key: answer_for(key, "key_change", ("segment",)),
        },
    )

    name = f"{prefix}segment_totals"
    (model,) = change.models
    assert model.name == name
    assert model.path == f"models/marts/marketing/{name}.sql"
    (answered,) = _questions(change)
    assert answered.chosen == f"name it {name}"
    assert answered.model == name
    (rename,) = [d for d in change.decisions if d.key == "assemble.rename.segment_totals"]
    assert f"renamed segment_totals to {name}" in rename.action, rename.action
    assert "The rename is not a migration." in rename.reason, rename.reason
    # The key card shows under the renamed model, and its test names it.
    assert _key_card(change).model == name
    out = tmp_path / "out"

    emit(change, committed_context("guide_shop"), out, remember=False)
    written = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert f"models/marts/marketing/{name}.sql" in written, written
    assert not [p for p in written if "/segment_totals" in p or p.startswith("segment_totals")]
    # The team describes the marketing models in one file (issue #102).
    yml = (out / "models/marts/marketing/_marketing.yml").read_text(encoding="utf-8")
    assert [entry["name"] for entry in yaml.safe_load(yml)["models"]][-1] == name, yml


def test_the_no_prefix_answer_keeps_the_name_of_the_script() -> None:
    pristine = convert(SCRIPT, project="guide_shop")
    (question,) = _questions(pristine)

    change = convert(
        SCRIPT,
        project="guide_shop",
        answers={question.key: answer_for(question, "no_prefix")},
    )

    assert [m.name for m in change.models] == ["segment_totals"]
    (answered,) = _questions(change)
    assert answered.chosen == "keep the name segment_totals"
    assert not [d for d in change.decisions if d.key == "assemble.rename.segment_totals"]


def test_a_prefix_that_the_folder_does_not_use_is_refused() -> None:
    (question,) = _questions(convert(SCRIPT, project="guide_shop"))

    with pytest.raises(ValueError, match="offers no 'prefix:stg_' option"):
        answer_for(question, "prefix:stg_")


def test_a_name_that_already_has_a_prefix_of_the_folder_asks_nothing() -> None:
    change = convert(SCRIPT.replace("segment_totals", "fct_segment_totals"), project="guide_shop")

    assert _questions(change) == []
    assert [m.name for m in change.models] == ["fct_segment_totals"]


def test_a_folder_of_one_prefix_and_unprefixed_models_asks_nothing(tmp_path: Path) -> None:
    """One prefix beside names with none is not several prefixes: the folder
    does not say that a new model takes the prefix, so nothing is asked."""
    change = convert(END_MODEL, context=_shop(tmp_path, ["fct_orders", "report"]))

    assert _questions(change) == []
    assert [m.name for m in change.models] == ["segment_totals"]


def test_a_folder_of_two_prefixes_and_unprefixed_models_offers_both_and_no_prefix(
    tmp_path: Path,
) -> None:
    change = convert(END_MODEL, context=_shop(tmp_path, ["fct_orders", "dim_shops", "report"]))

    (question,) = _questions(change)
    assert [o.answer_id for o in question.options] == ["prefix:dim_", "prefix:fct_", "no_prefix"]
    assert "dim_ in dim_shops, fct_ in fct_orders, and no prefix in report" in question.reason, (
        question.reason
    )


def test_the_card_says_the_usual_meaning_only_of_the_prefixes_that_have_one(
    tmp_path: Path,
) -> None:
    """agg_ has no usual meaning that the tool can say: only fct_ gets one."""
    change = convert(END_MODEL, context=_shop(tmp_path, ["agg_daily", "fct_orders"]))

    (question,) = _questions(change)
    assert "agg_ in agg_daily, and fct_ in fct_orders" in question.reason, question.reason
    assert "Usually, fct_ starts the name of a table of events" in question.reason
    assert "Usually, agg_" not in question.reason, question.reason
    assert "Usually, dim_" not in question.reason, question.reason
    assert "Your team can use this prefix in another way." in question.reason, question.reason


def test_the_card_says_no_usual_meaning_when_no_prefix_has_one(tmp_path: Path) -> None:
    change = convert(END_MODEL, context=_shop(tmp_path, ["agg_daily", "rpt_orders"]))

    (question,) = _questions(change)
    assert "Usually" not in question.reason + question.plain_reason, question.reason
    assert "another way" not in question.reason + question.plain_reason, question.reason


def test_a_folder_whose_models_use_no_prefix_asks_nothing(tmp_path: Path) -> None:
    change = convert(END_MODEL, context=_shop(tmp_path, ["orders", "returns"]))

    assert _questions(change) == []
    assert [m.name for m in change.models] == ["segment_totals"]


def test_the_prefix_question_and_its_rename_follow_the_rules_of_ste() -> None:
    """The prose that `test_ste_wording` reads from its fixtures, read here
    from guide_shop, the one fixture with a folder of several prefixes."""
    pristine = convert(SCRIPT, project="guide_shop")
    (question,) = _questions(pristine)
    answered = convert(
        SCRIPT,
        project="guide_shop",
        answers={question.key: answer_for(question, "prefix:fct_")},
    )
    checked = [
        d
        for change in (pristine, answered)
        for d in change.decisions
        if d.key in (question.key, "assemble.rename.segment_totals")
    ]
    assert len(checked) == 3

    found = [f for d in checked for text in _decision_texts(d) if text for f in findings(text)]
    found += question_findings(question.question) + question_findings(question.plain_question)
    assert not found, "\n".join(found)
