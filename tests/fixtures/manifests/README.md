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
