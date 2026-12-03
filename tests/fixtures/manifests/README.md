Committed dbt project maps (`target/manifest.json`), so tests read a real
dbt manifest without running dbt. `guide_shop.json` is the map of
`../projects/guide_shop`. Its `metadata.dbt_schema_version` is
`https://schemas.getdbt.com/dbt/manifest/v12.json` (dbt-core 1.12.8).

Regenerate it (needs `pip install -e ".[dev,dbt]"`):

    cd tests/fixtures/projects/guide_shop
    dbt parse --profiles-dir . --target dev
    cp target/manifest.json ../../manifests/guide_shop.json
    rm -rf target logs .user.yml

Then remove two machine-specific values from the copy: set
`metadata.user_id` to `null`, and set `root_path` of the seed
`seed.guide_shop.country_codes` to `/project` (dbt writes an absolute path).

The other seven fixture projects have a map here too (`core_platform.json`, `sources_outside_models.json`,
`jaffle_shop.json`, `nested_config.json`, `no_conventions.json`,
`sources_at_root.json`, `three_layers.json`, `with_sources.json`). Each one is
the map of `../projects/<name>`. The engine tests read them through
`fixture_context`.

Make one from a scratch copy of the project, so the committed fixture stays as
it is:

1. Copy the project folder to a scratch folder.
2. Write a `profiles.yml` there with one duckdb output named `dev`. The
   profile name must equal the `profile:` key of `dbt_project.yml`.
3. Run `<venv>/bin/dbt parse --profiles-dir . --target dev`.
4. Copy `target/manifest.json` to `manifests/<name>.json`, set
   `metadata.user_id` to `null` and replace any absolute root path with
   `/project`.

Four projects (`nested_config`, `no_conventions`, `sources_at_root`,
`with_sources`) have no `profile:` key and dbt refuses to parse without one.
Their scratch copy got `profile: default`. Two projects (`core_platform`,
`three_layers`) call `source('raw', ...)` for a source that no file declares,
and dbt refuses that too. Their scratch copy got the plain table name
(`raw.customers`, `raw.orders`) in place of the `source()` call. The maps hold
no source for these two, as the project files declare none.
