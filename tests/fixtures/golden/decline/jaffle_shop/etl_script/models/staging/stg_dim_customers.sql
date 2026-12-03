{{ config(
    materialized='table',
    grants={'select': ['reporting']}
) }}

SELECT
  id,
  name
FROM raw_customers
