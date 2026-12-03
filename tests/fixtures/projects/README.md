Miniature dbt projects that the tests use. Committed (never fetched) so
tests are deterministic and offline. `jaffle_shop/` mirrors the structure and
conventions of dbt-labs' jaffle_shop_duckdb (Apache-2.0). Its SQL bodies are
short, but each one reads the source or the models that the real project
reads, because the kind of a folder comes from what its models read in dbt's
map. Some other projects still use `select 1 as id`, where what the models
read does not matter to a test.

Each project is a valid dbt project: dbt parses each one, and its project map
is committed at `../manifests/<name>.json` (see the README there to make a
map). `tests/unit/test_fixture_maps.py` fails when a project and its map
disagree. `guide_shop/` is the dbt-duckdb project for the guide (setup, map,
tour). It also has seeds, exposures and tests.

`sources_outside_models/` declares its only source in `seeds/sources.yml`, not
under a model folder, and sets nested `vars:`.

`team_folder_names/` is a copy of `three_layers/` with its folders renamed to
`bronze/`, `silver/` and `gold/`. It proves that the engine places new models
by what the models of each folder read, not by the folder names.
