-- Order rollup, migrated from the warehouse

{{ config(
    materialized='table'
) }}

SELECT
  o.id,
  o.amount
FROM {{ source('raw', 'orders') }} AS o
