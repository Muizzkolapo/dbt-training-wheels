SELECT
  id,
  SUM(amount) AS total
FROM {{ ref('stg_order_totals') }}
GROUP BY
  id
