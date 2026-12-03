-- Payments for each order, from a mix of steps

WITH both_tables AS (
  SELECT
    o.id,
    p.amount
  FROM {{ source('jaffle_shop', 'raw_orders') }} AS o
  JOIN {{ source('jaffle_shop', 'raw_payments') }} AS p
    ON p.order_id = o.id
), refunds AS (
  SELECT
    order_id,
    refund_amount
  FROM {{ source('finance', 'refunds') }}
  WHERE
    refund_amount > 0
)
SELECT
  b.id,
  b.amount,
  r.refund_amount,
  x.*
FROM both_tables AS b
LEFT JOIN refunds AS r
  ON r.order_id = b.id
LEFT JOIN {{ source('finance', 'adjustments') }} AS x
  ON x.order_id = b.id
