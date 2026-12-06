"""With more than one folder of a kind, the folder nearest to what the model reads (issue #75).

Persona test on cagov/data-infrastructure: a model that reads procurement and
state_entities tables went to `models/intermediate/snowflake_cost_tracking/`,
"the first folder by path".
"""

from __future__ import annotations

from dbtw.core.assemble.layers import _first_of_kind, _nearest
from dbtw.core.context.types import LayerInfo


def _layer(path: str) -> LayerInfo:
    return LayerInfo(name=path.rsplit("/", 1)[-1], path=path, prefix="int_", materialization=None)


MIDDLES = (
    _layer("models/intermediate/procurement"),
    _layer("models/intermediate/snowflake_cost_tracking"),
    _layer("models/intermediate/state_entities"),
)


def test_the_folder_with_the_name_of_what_the_model_reads_wins():
    near = ("models/staging/procurement", "procurement")
    assert _nearest(MIDDLES, near) == MIDDLES[0]
    target = _first_of_kind("int_spend", "middle", MIDDLES, near)
    assert target.folder == "models/intermediate/procurement"
    assert "the folder with the name of what int_spend reads" in target.reason


def test_a_tie_keeps_the_first_folder_by_path_and_says_so():
    near = ("models/staging/procurement", "models/staging/state_entities")
    assert _nearest(MIDDLES, near) is None
    target = _first_of_kind("int_spend", "middle", MIDDLES, near)
    assert target.folder == "models/intermediate/procurement"
    assert "the first folder by path" in target.reason


def test_nothing_near_keeps_the_first_folder_by_path():
    assert _nearest(MIDDLES, ()) is None
    assert _nearest(MIDDLES, ("models/staging/orders", "shop")) is None
    target = _first_of_kind("int_x", "middle", MIDDLES, ("shop",))
    assert target.folder == MIDDLES[0].path
    assert "the first folder by path" in target.reason


def test_the_match_is_on_a_whole_folder_name_with_no_case():
    near = ("STATE_ENTITIES",)
    assert _nearest(MIDDLES, near) == MIDDLES[2]
    assert _nearest(MIDDLES, ("state",)) is None
