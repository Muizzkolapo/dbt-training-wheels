{{ config(
    materialized='table'
) }}

SELECT
  occurred_at AS day,
  COUNT(*) AS total
FROM {{ source('raw', 'events') }}
GROUP BY
  occurred_at
