-- Paid amount for each customer

WITH orders AS (
  SELECT
    id,
    customer_id,
    amount
  FROM {{ source('shop', 'orders') }}
  WHERE
    status <> 'deleted'
), payments AS (
  SELECT
    order_id,
    paid_amount
  FROM {{ source('shop', 'payments') }}
), joined AS (
  SELECT
    o.customer_id,
    p.paid_amount
  FROM orders AS o
  JOIN payments AS p
    ON p.order_id = o.id
)
SELECT
  customer_id,
  SUM(paid_amount) AS paid
FROM joined
GROUP BY
  customer_id
