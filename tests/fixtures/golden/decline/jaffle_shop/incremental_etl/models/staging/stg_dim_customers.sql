{{ config(
    materialized='incremental',
    incremental_strategy='merge',
    unique_key='customer_id'
) }}

SELECT
  s.customer_id,
  s.name
FROM {{ source('raw', 'customers') }} AS s
