"""A read with a database finds the declared source of that relation (issue #73).

Persona test on Snowflake: `RAW_DEV.state_entities.base_entities`, where the
source declares `database: RAW_DEV`, was "left as written: source
declarations carry no database". dbt sources have a database: dbt fills it
from the YAML or from the target.
"""

from __future__ import annotations

from tests.unit.assemble.helpers import convert

# The committed jaffle_shop map: the source jaffle_shop reads memory.main.raw_*.


def test_a_read_with_the_database_of_the_source_is_its_source():
    change = convert("SELECT id, status FROM memory.main.raw_orders")
    body = change.models[0].body
    assert "{{ source('jaffle_shop', 'raw_orders') }}" in body
    assert "memory." not in body
    # The source is declared already: no new source entry.
    assert change.sources == ()


def test_the_database_matches_with_no_case():
    change = convert("SELECT id FROM MEMORY.MAIN.RAW_ORDERS")
    assert "{{ source('jaffle_shop', 'raw_orders') }}" in change.models[0].body


def test_another_database_stays_as_written_with_a_true_reason():
    change = convert("SELECT id FROM prod.main.raw_orders")
    body = change.models[0].body
    assert "source(" not in body
    unresolved = [d for d in change.decisions if d.key.startswith("assemble.rewrite_unresolved.")]
    assert unresolved
    said = " ".join(d.reason + d.action for d in unresolved)
    assert "carry no database" not in said
