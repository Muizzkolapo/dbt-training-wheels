"""A production project map made from a development parse, for the setup and build tests.

The committed map of `guide_shop` is a parse with the `dev` target: every
model and seed is in schema `dbt_dana`. The production map that a team keeps
(the state of `--defer`) is a parse with the `prod` target, which writes to
schema `analytics`. The guide refuses a target that writes where production
writes, so a test that uses one map for both would test a refused setup.
"""

from __future__ import annotations

import json
from pathlib import Path

DEV_SCHEMA = "dbt_dana"
PROD_SCHEMA = "analytics"


def production_manifest(dev: Path, dest: Path, *, schema: str = PROD_SCHEMA) -> Path:
    """Write to `dest` the map of `dev` as the `prod` target writes it, and return `dest`.

    Each node whose schema starts with `dbt_dana` gets `schema` in place of
    that part, as dbt's `generate_schema_name` does: `dbt_dana_marts` becomes
    `analytics_marts`. A node in another schema (the map of another fixture
    project) gets `schema` and `_` before its schema. Sources keep their
    schema: both targets read the same raw tables. A node with no schema (a
    map that a test makes by hand) is kept.
    """
    manifest = json.loads(dev.read_text(encoding="utf-8"))
    for node in manifest["nodes"].values():
        written = node.get("schema")
        if not written:
            continue
        if written.startswith(DEV_SCHEMA):
            node["schema"] = schema + written[len(DEV_SCHEMA) :]
        else:
            node["schema"] = f"{schema}_{written}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(manifest), encoding="utf-8")
    return dest
