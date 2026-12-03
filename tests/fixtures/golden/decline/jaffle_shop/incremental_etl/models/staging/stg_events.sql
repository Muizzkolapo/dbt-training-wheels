-- Event and dimension loads, migrated from the warehouse

{{ config(
    materialized='incremental',
    incremental_strategy='append'
) }}

SELECT
  event_id,
  occurred_at
FROM {{ source('raw', 'events') }}
WHERE
  occurred_at > '2024-01-01'
