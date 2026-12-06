"""A folder for each domain, with the kinds below it (issue #75).

Persona test on twitter-trending: `models/twitter_trending/staging/twitter/`
holds the stg_ models, and the tour said "This project has no folder of
staging models". The first folder below `models/` held every kind.
"""

from __future__ import annotations

from pathlib import Path

from tests.contexts import context_of, edited_map

from dbtw.core.context import ProjectContext

MODELS: dict[str, str | None] = {
    "models/tw/staging/twitter/stg_tweets.sql": None,
    "models/tw/staging/twitter/stg_users.sql": None,
    "models/tw/marts/fct_trending.sql": "table",
    "models/tw/marts/dim_users.sql": "table",
}
SOURCES = [("models/tw/staging/twitter/_sources.yml", "twitter", t) for t in ("tweets", "users")]
READS = {
    "stg_tweets": ["twitter.tweets"],
    "stg_users": ["twitter.users"],
    "fct_trending": ["stg_tweets", "stg_users"],
    "dim_users": ["stg_users"],
}


def _context(tmp_path: Path, models=MODELS, reads=READS) -> ProjectContext:
    (tmp_path / "dbt_project.yml").write_text("name: tw\nconfig-version: 2\n")
    for path in models:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("select 1 as id")
    manifest = edited_map(tmp_path, "no_conventions", models=models, sources=SOURCES, reads=reads)
    return context_of(tmp_path, manifest)


def test_the_kinds_below_a_domain_folder_are_its_layers(tmp_path: Path) -> None:
    ctx = _context(tmp_path)
    kinds = dict(ctx.folder_kinds)
    assert kinds["models/tw/staging"] == "clean_up"
    assert kinds["models/tw/marts"] == "end"
    assert "models/tw" not in kinds
    staging = next(layer for layer in ctx.layers if layer.path == "models/tw/staging")
    assert staging.prefix == "stg_"
    assert ("models/tw/staging/twitter", "twitter") in ctx.clean_up_sources


def test_a_folder_of_one_kind_is_not_split(tmp_path: Path) -> None:
    models: dict[str, str | None] = {
        "models/marts/finance/fct_a.sql": None,
        "models/marts/sales/fct_b.sql": None,
        "models/staging/twitter/stg_tweets.sql": None,
        "models/staging/twitter/stg_users.sql": None,
    }
    reads = {
        "stg_tweets": ["twitter.tweets"],
        "stg_users": ["twitter.users"],
        "fct_a": ["stg_tweets"],
        "fct_b": ["stg_users"],
    }
    ctx = _context(tmp_path, models, reads)
    kinds = dict(ctx.folder_kinds)
    assert kinds["models/staging"] == "clean_up"
    assert kinds["models/marts/finance"] == "end"
