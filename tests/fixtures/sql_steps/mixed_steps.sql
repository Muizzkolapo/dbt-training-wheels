-- Payments for each order, from a mix of steps
CREATE TABLE order_payments AS
WITH both_tables AS (
    SELECT o.id, p.amount
    FROM main.raw_orders AS o
    JOIN main.raw_payments AS p ON p.order_id = o.id
),
refunds AS (
    SELECT order_id, refund_amount FROM finance.refunds WHERE refund_amount > 0
)
SELECT b.id, b.amount, r.refund_amount, x.*
FROM both_tables AS b
LEFT JOIN refunds AS r ON r.order_id = b.id
LEFT JOIN finance.adjustments AS x ON x.order_id = b.id;
