from pathlib import Path

from tests.contexts import committed_context

FIXTURES = Path(__file__).parents[2] / "fixtures" / "projects"


def _layer(ctx, name):
    return next(layer for layer in ctx.layers if layer.name == name)


def test_all_models_found_and_placed():
    ctx = committed_context("jaffle_shop")
    by_name = {m.name: m for m in ctx.existing_models}
    assert set(by_name) == {
        "customers",
        "orders",
        "stg_customers",
        "stg_orders",
        "stg_payments",
    }
    assert by_name["stg_orders"].layer == "models/staging"
    assert by_name["stg_orders"].path == "models/staging/stg_orders.sql"
    assert by_name["customers"].layer == "models"


def test_files_outside_model_paths_are_excluded():
    ctx = committed_context("jaffle_shop")
    assert "notes" not in {m.name for m in ctx.existing_models}


def test_staging_prefix_detected_with_evidence():
    ctx = committed_context("jaffle_shop")
    assert _layer(ctx, "staging").prefix == "stg_"
    det = {d.key: d for d in ctx.detections}["layer.models/staging.prefix"]
    assert det.status == "detected"
    assert det.value == "stg_"
    assert "3 of 3" in det.evidence and "models/staging" in det.evidence


def test_root_layer_has_no_prefix_as_a_detected_finding():
    ctx = committed_context("jaffle_shop")
    assert _layer(ctx, "root").prefix is None
    det = {d.key: d for d in ctx.detections}["layer.models.prefix"]
    assert det.status == "detected"
    assert det.value is None


def test_materializations_resolved_from_config():
    ctx = committed_context("jaffle_shop")
    assert _layer(ctx, "staging").materialization == "view"
    assert _layer(ctx, "root").materialization == "table"  # project default
    det = {d.key: d for d in ctx.detections}["layer.models/staging.materialization"]
    assert det.status == "detected"
    assert det.value == "view"
    assert "models in models/staging" in det.evidence


def test_rfc_acceptance_jaffle_shop():
    """RFC §7: pointed at jaffle_shop, the reader reports stg_ prefix, no
    intermediate layer, marts at the model-path root, table project-wide with
    view for staging, and existing sources — with provenance for each."""
    ctx = committed_context("jaffle_shop")

    layer_names = {layer.name for layer in ctx.layers}
    assert layer_names == {"root", "staging"}  # no intermediate layer
    assert _layer(ctx, "staging").prefix == "stg_"
    assert _layer(ctx, "staging").materialization == "view"
    assert _layer(ctx, "root").materialization == "table"
    assert [(s.source_name, s.table, s.declared_in) for s in ctx.existing_sources] == [
        ("jaffle_shop", "raw_customers", "models/staging/_sources.yml"),
        ("jaffle_shop", "raw_orders", "models/staging/_sources.yml"),
        ("jaffle_shop", "raw_payments", "models/staging/_sources.yml"),
    ]

    # every layer convention has a provenance record
    keys = {d.key for d in ctx.detections}
    for layer in ctx.layers:
        assert f"layer.{layer.path}.prefix" in keys
        assert f"layer.{layer.path}.materialization" in keys
    assert all(d.evidence for d in ctx.detections)
