"""The record of a drafted materialization tells the truth about the file.

Persona round after S4, finding 14: "What your SQL does" said
`created model segment_totals (materialized='table')`, and the model file had
no config. The file was right: `table` is the default of the folder, so the
config is omitted and the folder default applies (spec 6.6.5). The record of
the draft must then say that the file has no config (its action), and why
(its reason), each one time.
"""

from __future__ import annotations

from tests.unit.assemble.helpers import convert

from dbtw.core.context import ProjectContext
from dbtw.core.passes import Decision

# Two raw tables joined, with nothing that reads the model: an end model of
# guide_shop. Its CREATE TABLE drafts materialized='table', the default of
# the team's end folder.
_TABLE = (
    "CREATE TABLE segment_totals AS SELECT o.customer_id, SUM(o.amount) AS total "
    "FROM shop.orders o JOIN shop.customers c ON c.id = o.customer_id "
    "GROUP BY o.customer_id"
)
# The same model as a view: not the folder default, so the file keeps its config.
_VIEW = _TABLE.replace("CREATE TABLE", "CREATE VIEW")


def _build_record(sql: str) -> Decision:
    change = convert(sql, project="guide_shop")
    (record,) = [d for d in change.decisions if d.key.startswith("tier1.build.")]
    return record


def test_a_default_materialization_record_says_that_the_file_has_no_config() -> None:
    change = convert(_TABLE, project="guide_shop")
    (model,) = change.models
    assert model.materialization is None  # the file has no config
    folder = model.path.rsplit("/", 1)[0]
    record = _build_record(_TABLE)
    # The action says what the file is. The reason says why. A page that
    # shows the two shows no sentence two times (persona round 5, V6).
    assert record.action.endswith(". The file of segment_totals has no materialized config.")
    assert record.reason.endswith(
        f". The folder {folder}/ has the default 'table', so the file of segment_totals "
        "does not say it again."
    )
    assert "has no materialized config" not in record.reason
    assert f"{folder}/" not in record.action
    assert f"{folder}/" in record.plain_reason


def test_a_materialization_that_is_not_the_default_keeps_its_record() -> None:
    change = convert(_VIEW, project="guide_shop")
    (model,) = change.models
    assert model.materialization == "view"
    record = _build_record(_VIEW)
    assert record.action == "The tool makes the model segment_totals with materialized='view'."
    assert "no materialized config" not in record.reason


def test_a_model_takes_the_default_of_the_nearest_folder() -> None:
    """An end folder can hold another end folder below it, each with its own
    default. The model takes the default of the folder that holds its file."""
    import dataclasses

    from tests.unit.assemble.helpers import context_for

    from dbtw.core.assemble.assembler import built_as
    from dbtw.core.context import LayerInfo

    base = context_for("guide_shop")
    daily = LayerInfo("daily", "models/marts/marketing/daily", None, "view")
    ctx = dataclasses.replace(base, layers=(*base.layers, daily))
    (model,) = convert(_TABLE, project="guide_shop").models
    below = dataclasses.replace(model, path="models/marts/marketing/daily/segment_totals.sql")
    assert built_as(model, ctx) == "table"
    assert built_as(below, ctx) == "view"


def _end_layer_as(materialization: str | None, *, unset: bool) -> ProjectContext:
    """The guide_shop context, its end folder set to `materialization`."""
    import dataclasses

    from tests.unit.assemble.helpers import context_for

    base = context_for("guide_shop")
    end = {path for path, kind in base.folder_kinds if kind == "end"}
    layers = tuple(
        dataclasses.replace(layer, materialization=materialization, unset=unset)
        if layer.path in end
        else layer
        for layer in base.layers
    )
    return dataclasses.replace(base, layers=layers)


def test_a_query_in_a_folder_whose_models_set_nothing_has_no_config() -> None:
    """mdsfest (issue #102): no model of the team sets materialized, so dbt
    builds each as a view. A plain query is a view too, and the file wrote
    materialized='view', the one model of the project that says it."""
    query = _TABLE.replace("CREATE TABLE segment_totals AS ", "")
    ctx = _end_layer_as(None, unset=True)
    (model,) = convert(query, context=ctx).models
    assert model.materialization is None


def test_a_query_in_a_folder_whose_models_disagree_keeps_its_config() -> None:
    query = _TABLE.replace("CREATE TABLE segment_totals AS ", "")
    ctx = _end_layer_as(None, unset=False)
    (model,) = convert(query, context=ctx).models
    assert model.materialization == "view"


def test_a_query_in_a_folder_of_external_models_takes_external() -> None:
    """tw_campaign_finance (issue #102): the mart folder is `external`."""
    query = _TABLE.replace("CREATE TABLE segment_totals AS ", "")
    ctx = _end_layer_as("external", unset=False)
    (model,) = convert(query, context=ctx).models
    assert model.materialization is None
