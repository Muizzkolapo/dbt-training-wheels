# dbt show output

Recorded with dbt-core 1.12.8 and dbt-duckdb 1.11.1 on the `guide_shop` fixture:

    dbt show --inline "<sql>" --limit 5 --output json --log-format text \
      --target dev --defer --state <prod state>

- `ok.txt`: stdout of `select count(*) as n, 'x' as s, cast(null as integer) as z from {{ ref('fct_orders') }}`. Exit 0, stderr empty.
- `fail.txt`: stdout of `select nope from {{ ref('fct_orders') }}`. Exit 2, stderr empty.

Shape:

- stdout has log lines first. They start with the ANSI code ESC `[0m`.
- Then one pretty-printed JSON block over many lines: `{"show": [ {column: value, ...}, ... ]}`.
- The key is `show`. Its value is a list with one object per row. Keys are column names. Values keep JSON types (`2`, `"x"`, `null`).
- The `ref` in the inline SQL resolved to the deferred production table.
- On failure there is no JSON. The error is a log block: the line `[ERROR]: Encountered an error:`, then `Runtime Error` and indented lines, ending with a blank-padded line.
