"""A plain query takes the materialization of its team folder (issue #74).

Persona test on CountMoney: the marts of the team are built as a table, from
dbt_project.yml. A plain SELECT was written with materialized='view', so the
new model was the one exception in the folder. The guide asked nothing.
"""

from __future__ import annotations

import dataclasses

from tests.contexts import committed_context
from tests.unit.assemble.helpers import convert

from dbtw.core.context import ProjectContext

QUERY = "SELECT customer_id, count(*) AS n FROM main.orders GROUP BY 1"


def _staging_as(materialization: str) -> ProjectContext:
    ctx = committed_context("jaffle_shop")
    layers = tuple(
        dataclasses.replace(layer, materialization=materialization)
        if layer.name == "staging"
        else layer
        for layer in ctx.layers
    )
    return dataclasses.replace(ctx, layers=layers)


def _select_record(change):
    return next(d for d in change.decisions if d.key.startswith("tier1.select."))


def _team_records(change):
    return [d for d in change.decisions if "Your team builds each model" in d.reason]


def test_a_query_in_a_table_folder_is_a_table_with_no_config():
    change = convert(QUERY, context=_staging_as("table"))
    model = change.models[0]
    assert model.materialization is None
    assert "materialized" not in model.body
    record = _select_record(change)
    assert "materialized='view'" not in record.action + record.reason
    assert "saves no rows" not in record.plain_reason
    assert "has no materialized config" in record.action
    assert "in models/staging/ as a table" in record.reason
    assert "keeps its rows" in record.plain_reason
    # The select record says it. No second record for the omission.
    assert not [d for d in change.decisions if d.key.startswith("assemble.materialization.")]


def test_a_query_in_a_view_folder_writes_no_config_as_before():
    change = convert(QUERY)
    assert change.models[0].materialization is None
    assert not _team_records(change)
    assert "materialized='view'" in _select_record(change).action


def test_an_ephemeral_or_incremental_folder_does_not_change_the_query():
    for default in ("ephemeral", "incremental"):
        change = convert(QUERY, context=_staging_as(default))
        assert change.models[0].materialization == "view", default
        assert not _team_records(change)


def test_a_create_table_keeps_its_own_build():
    sql = "CREATE TABLE main.order_counts AS " + QUERY
    change = convert(sql, context=_staging_as("view"))
    assert change.models[0].materialization == "table"
    assert not _team_records(change)


def test_an_asked_materialization_wins():
    first = convert(QUERY, context=_staging_as("table"))
    name = first.models[0].name
    change = convert(QUERY, context=_staging_as("table"), materializations={name: "view"})
    assert change.models[0].materialization == "view"
    assert not _team_records(change)
