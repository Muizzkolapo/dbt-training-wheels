{{ config(
    materialized='table'
) }}

SELECT
  order_id,
  amount
FROM raw_orders
WHERE
  order_date >= @start_date
