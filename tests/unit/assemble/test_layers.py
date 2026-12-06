from pathlib import Path

import pytest
from tests.contexts import committed_context
from tests.unit.assemble.helpers import convert

from dbtw.core.assemble.assembler import groups_rows
from dbtw.core.assemble.layers import placement_for, team_folders
from dbtw.core.context import FolderKind, LayerInfo, ProjectContext

FIXTURES = Path(__file__).parents[2] / "fixtures" / "projects"


def _ctx(*layers: tuple[LayerInfo, FolderKind]) -> ProjectContext:
    return ProjectContext(
        root=Path("/nowhere"),
        project_name="p",
        model_paths=("models",),
        layers=tuple(layer for layer, _ in layers),
        existing_models=(),
        existing_sources=(),
        vars_declared=(),
        detections=(),
        folder_kinds=tuple(sorted((layer.path, kind) for layer, kind in layers)),
        clean_up_sources=(),
        packages=(),
        seed_paths=("seeds",),
        existing_seeds=(),
        test_paths=("tests",),
        source_keys=(),
        model_keys=(),
        key_rule_folders=(),
    )


def _layer(name: str, path: str) -> LayerInfo:
    return LayerInfo(name=name, path=path, prefix=None, materialization=None)


def test_jaffle_shop_folders_come_from_the_real_project():
    folders = team_folders(committed_context("jaffle_shop"))
    assert [la.path for la in folders["clean_up"]] == ["models/staging"]
    assert folders["clean_up"][0].prefix == "stg_"
    assert folders["middle"] == ()  # jaffle_shop has no middle folder
    # Its end models live at the model-path root.
    assert [la.name for la in folders["end"]] == ["root"]


def test_team_folders_follow_the_kinds_not_the_names():
    folders = team_folders(
        _ctx(
            (_layer("staging", "models/staging"), "end"),
            (_layer("core", "models/core"), "clean_up"),
            (_layer("marts", "models/marts"), "middle"),
        )
    )
    assert [la.name for la in folders["clean_up"]] == ["core"]
    assert [la.name for la in folders["middle"]] == ["marts"]
    assert [la.name for la in folders["end"]] == ["staging"]


def test_team_folders_of_one_kind_are_in_path_order():
    folders = team_folders(
        _ctx(
            (_layer("sales", "models/sales"), "end"),
            (_layer("finance", "models/finance"), "end"),
        )
    )
    assert [la.path for la in folders["end"]] == ["models/finance", "models/sales"]


def test_no_layers_means_no_folders():
    assert team_folders(_ctx()) == {"clean_up": (), "middle": (), "end": ()}


def test_a_layer_with_no_kind_is_a_dbtw_bug():
    layer = _layer("marts", "models/marts")
    ctx = ProjectContext(
        root=Path("/nowhere"),
        project_name="p",
        model_paths=("models",),
        layers=(layer,),
        existing_models=(),
        existing_sources=(),
        vars_declared=(),
        detections=(),
        folder_kinds=(),
        clean_up_sources=(),
        packages=(),
        seed_paths=("seeds",),
        existing_seeds=(),
        test_paths=("tests",),
        source_keys=(),
        model_keys=(),
        key_rule_folders=(),
    )
    with pytest.raises(ValueError, match="no kind for the layer models/marts"):
        team_folders(ctx)


def test_placement_for_a_model_reading_one_raw_table_is_clean_up_and_not_asked():
    deps = {"a": frozenset(), "b": frozenset({"a"})}
    dependents = {"a": frozenset({"b"}), "b": frozenset()}
    placement = placement_for("a", deps, dependents, tables=1, reads=1)
    assert (placement.kind, placement.asked) == ("clean_up", False)


def test_placement_for_consumed_middle_model_is_middle_and_not_asked():
    deps = {"a": frozenset(), "b": frozenset({"a"}), "c": frozenset({"b"})}
    dependents = {"a": frozenset({"b"}), "b": frozenset({"c"}), "c": frozenset()}
    placement = placement_for("b", deps, dependents, tables=0, reads=0)
    assert (placement.kind, placement.asked) == ("middle", False)


def test_placement_for_leaf_model_is_end_and_asked():
    deps = {"a": frozenset(), "b": frozenset({"a"})}
    dependents = {"a": frozenset({"b"}), "b": frozenset()}
    placement = placement_for("b", deps, dependents, tables=0, reads=0)
    assert (placement.kind, placement.asked) == ("end", True)


def test_placement_for_a_model_joining_two_raw_tables_is_not_clean_up():
    """A clean-up model tidies one raw table and joins nothing, as the
    glossary tells the reader of a staging model. A model that combines two
    is the next kind: middle when something reads it, end when nothing does.
    Both are guesses, so both are asked."""
    deps = {"a": frozenset(), "b": frozenset({"a"})}
    dependents = {"a": frozenset({"b"}), "b": frozenset()}
    read = placement_for("a", deps, dependents, tables=2, reads=2)
    alone = placement_for("a", {"a": frozenset()}, {"a": frozenset()}, tables=3, reads=3)
    assert (read.kind, read.asked, read.tables, read.reads) == ("middle", True, 2, 2)
    assert (alone.kind, alone.asked, alone.tables, alone.reads) == ("end", True, 3, 3)


def test_placement_for_a_model_reading_no_table_is_clean_up():
    """`SELECT 1` reads nothing to combine, so the one-table rule holds."""
    placement = placement_for("a", {"a": frozenset()}, {"a": frozenset()}, tables=0, reads=0)
    assert (placement.kind, placement.asked) == ("clean_up", False)


def test_placement_for_a_self_join_of_one_raw_table_is_not_clean_up():
    """One table read two times is a join. The rule decides on reads."""
    placement = placement_for("a", {"a": frozenset()}, {"a": frozenset()}, tables=1, reads=2)
    assert (placement.kind, placement.asked) == ("end", True)


def test_a_layer_holds_its_sub_folders_unless_it_is_a_model_path_root():
    from dbtw.core.assemble.layers import layer_holds

    named_root = _layer("root", "models/root")
    model_path_root = _layer("root", "models")
    staging = _layer("staging", "models/staging")

    assert layer_holds(named_root, "models/root/shop", ("models",))
    assert layer_holds(staging, "models/staging/shop", ("models",))
    assert layer_holds(model_path_root, "models", ("models",))
    assert not layer_holds(model_path_root, "models/marts", ("models",))
    assert not layer_holds(staging, "models/staging_old", ("models",))


def test_placement_for_a_model_reading_a_project_model_is_not_clean_up():
    """A model that reads a model the project already has (`stg_orders`) reads
    a model, so it is not a clean-up model (spec 6.6.1). Nothing here reads
    it, so it looks like an end model, which is a guess and is asked. A model
    of this conversion that reads it makes it a middle model."""
    alone = placement_for(
        "a", {"a": frozenset()}, {"a": frozenset()}, tables=1, reads=1, reads_models=True
    )
    read = placement_for(
        "a",
        {"a": frozenset(), "b": frozenset({"a"})},
        {"a": frozenset({"b"}), "b": frozenset()},
        tables=1,
        reads=1,
        reads_models=True,
    )
    assert (alone.kind, alone.rule, alone.asked) == ("end", "reads_project_models", True)
    assert (read.kind, read.rule, read.asked) == ("middle", "read_by_models", False)


@pytest.mark.parametrize("project", ["jaffle_shop", "three_layers"])
def test_a_model_that_groups_the_rows_of_one_table_is_not_a_clean_up_model(project: str) -> None:
    """Issue #101 (tw_campaign_finance). convert put an aggregate of one raw
    table into staging, with the stg_ prefix. A clean-up model keeps one row
    for each row of its raw table."""
    grouped = convert(
        "CREATE TABLE totals AS SELECT customer_id, count(*) AS n FROM shop.orders "
        "GROUP BY customer_id",
        project=project,
    )
    (model,) = grouped.models
    assert model.name == "totals"
    assert "staging" not in model.path
    # A window function keeps each row: still a clean-up model.
    windowed = convert(
        "CREATE TABLE ranked AS SELECT id, sum(amount) OVER (PARTITION BY customer_id) AS t "
        "FROM shop.orders",
        project=project,
    )
    (model,) = windowed.models
    assert "staging" in model.path


@pytest.mark.parametrize(
    ("body", "groups"),
    [
        ("SELECT a, count(*) FROM t GROUP BY a", True),
        ("SELECT DISTINCT a FROM t", True),
        ("SELECT max(a) FROM t", True),
        ("SELECT a, sum(b) OVER (PARTITION BY a) FROM t", False),
        ("SELECT a, lower(b) FROM t", False),
        ("WITH g AS (SELECT a, count(*) AS n FROM t GROUP BY a) SELECT * FROM g", True),
    ],
)
def test_groups_rows(body: str, groups: bool) -> None:
    assert groups_rows(body, None) is groups
