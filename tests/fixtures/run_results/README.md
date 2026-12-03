# run_results fixtures

Both files are real `target/run_results.json` output of dbt-core 1.12.8 with
dbt-duckdb. Schema version: `https://schemas.getdbt.com/dbt/run-results/v6.json`.

- `ok.json`: the copy of `tests/fixtures/projects/guide_shop` with the `shop`
  sources filled (as in `tests/e2e/test_guide_setup_real_dbt.py`), then
  `dbt build --target prod`. 13 nodes pass. The exposure has status `no-op`.
- `failed.json`: the same project with three `null` customer ids (so the test
  `not_null_stg_shop__customers_customer_id` has status `fail`, failures 3) and
  `stg_shop__orders` reading a column that does not exist (status `error`).
  dbt marks the nodes after them `skipped`.

Cleanup: the project folder path became `/PROJECT` and the invocation id became
all zeros. Nothing else changed.
