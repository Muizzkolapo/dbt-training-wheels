Miniature dbt projects used as reader fixtures. Committed (never fetched) so
tests are deterministic and offline. `jaffle_shop/` mirrors the structure and
conventions of dbt-labs' jaffle_shop_duckdb (Apache-2.0). Its SQL bodies are
short, but each one reads the source or the models that the real project
reads, because the kind of a folder comes from what its models read in dbt's
map. Some other projects still use `select 1 as id`, where what the models
read does not matter to a test.

`guide_shop/` is a dbt-duckdb project for the guide (setup, map, tour). Unlike
the others it is real: dbt parses it. Its project map is committed at
`../manifests/guide_shop.json` (see the README there to regenerate it).

`sources_outside_models/` declares its only source in `seeds/sources.yml`, not
under a model folder, and sets nested `vars:`. It has a map at
`../manifests/sources_outside_models.json`. Every other project here has a map
in that folder too.

`team_folder_names/` is a copy of `three_layers/` with its folders renamed to
`bronze/`, `silver/` and `gold/`. It proves that the engine places new models
by what the models of each folder read, not by the folder names.
