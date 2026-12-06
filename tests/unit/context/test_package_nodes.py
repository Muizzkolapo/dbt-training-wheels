"""The models of a dbt package are not models of the team (issue #77).

Persona test on dbt_datawaves_wallet_labels: the tour listed the folders of
a package as folders of the team, with their rules. A bare read of a package
model stayed a raw table name.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.contexts import MANIFESTS, PROJECTS
from tests.unit.assemble.helpers import convert

from dbtw.core.context.from_map import context_from_map
from dbtw.core.projectmap import load_map

PACKAGE = "nft_pkg"


def _with_package_model(tmp_path: Path) -> Path:
    manifest = json.loads((MANIFESTS / "jaffle_shop.json").read_text(encoding="utf-8"))
    for name, path in (
        ("nft_trades", "models/nft/nft_trades.sql"),
        ("nft_mints", "models/staging/nft_mints.sql"),
    ):
        unique_id = f"model.{PACKAGE}.{name}"
        manifest["nodes"][unique_id] = {
            "unique_id": unique_id,
            "resource_type": "model",
            "package_name": PACKAGE,
            "name": name,
            "original_file_path": path,
            "config": {"materialized": "table"},
            "unrendered_config": {},
            "raw_code": "select 1 as id",
            "description": "",
            "columns": {},
            "meta": {},
        }
        manifest["parent_map"][unique_id] = []
        manifest["child_map"][unique_id] = []
    written = tmp_path / "manifest.json"
    written.write_text(json.dumps(manifest), encoding="utf-8")
    return written


def test_a_package_model_makes_no_folder_of_the_team(tmp_path: Path) -> None:
    project_map = load_map(PROJECTS / "jaffle_shop", _with_package_model(tmp_path))
    paths = {folder.path for folder in project_map.folders}
    assert "models/nft" not in paths
    staging = next(f for f in project_map.folders if f.path == "models/staging")
    assert not [u for u in staging.models if u.startswith(f"model.{PACKAGE}.")]


def test_a_bare_read_of_a_package_model_is_its_ref(tmp_path: Path) -> None:
    ctx = context_from_map(load_map(PROJECTS / "jaffle_shop", _with_package_model(tmp_path)))
    assert ctx.package_models == ("nft_mints", "nft_trades")
    assert "nft_trades" not in {m.name for m in ctx.existing_models}
    change = convert("SELECT id FROM nft_trades", context=ctx)
    assert "{{ ref('nft_trades') }}" in change.models[0].body
    assert change.sources == ()


def test_a_package_model_counts_in_no_rule_of_the_team(tmp_path: Path) -> None:
    from dbtw.core.rules import _descriptions, detect_rules

    plain = load_map(PROJECTS / "jaffle_shop", MANIFESTS / "jaffle_shop.json")
    with_package = load_map(PROJECTS / "jaffle_shop", _with_package_model(tmp_path))
    assert detect_rules(with_package) == detect_rules(plain)
    # The rule of descriptions applies to the models of the project only.
    (rule,) = _descriptions(with_package)
    (before,) = _descriptions(plain)
    assert rule.applies_to == before.applies_to


def _with_package_source(tmp_path: Path) -> Path:
    manifest = json.loads((MANIFESTS / "jaffle_shop.json").read_text(encoding="utf-8"))
    template = next(iter(manifest["sources"].values()))
    unique_id = f"source.{PACKAGE}.ethereum.transactions"
    manifest["sources"][unique_id] = {
        **template,
        "unique_id": unique_id,
        "package_name": PACKAGE,
        "source_name": "ethereum",
        "name": "transactions",
        "identifier": "transactions",
        "schema": "ethereum",
        "path": "models/sources.yml",
        "original_file_path": "models/sources.yml",
        "fqn": [PACKAGE, "ethereum", "transactions"],
        "relation_name": '"memory"."ethereum"."transactions"',
    }
    manifest["parent_map"][unique_id] = []
    manifest["child_map"][unique_id] = []
    written = tmp_path / "manifest.json"
    written.write_text(json.dumps(manifest), encoding="utf-8")
    return written


def test_a_read_of_a_package_source_is_that_source_and_is_not_declared_again(
    tmp_path: Path,
) -> None:
    """dbt_datawaves_wallet_labels: package sources were declared again as
    new sources of the project."""
    ctx = context_from_map(load_map(PROJECTS / "jaffle_shop", _with_package_source(tmp_path)))
    assert [(s.source_name, s.table) for s in ctx.package_sources] == [("ethereum", "transactions")]
    assert "ethereum" not in {s.source_name for s in ctx.existing_sources}
    change = convert("SELECT hash, value FROM ethereum.transactions", context=ctx)
    assert "{{ source('ethereum', 'transactions') }}" in change.models[0].body
    assert change.sources == ()
