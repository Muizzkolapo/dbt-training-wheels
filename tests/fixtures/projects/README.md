Miniature dbt projects used as reader fixtures. Committed (never fetched) so
tests are deterministic and offline. `jaffle_shop/` mirrors the structure and
conventions of dbt-labs' jaffle_shop_duckdb (Apache-2.0); SQL bodies are
placeholders (`select 1 as id`) because the reader never parses SQL contents.

`guide_shop/` is a dbt-duckdb project for the guide (setup, map, tour). Unlike
the others it is real: dbt parses it. Its project map is committed at
`../manifests/guide_shop.json` (see the README there to regenerate it).
