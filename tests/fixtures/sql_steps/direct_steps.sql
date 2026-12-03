-- Orders with the name and region of the customer
CREATE TABLE order_regions AS
SELECT o.id, o.amount, c.name, r.region_name
FROM raw.orders AS o
JOIN raw.customers AS c ON c.id = o.customer_id
JOIN raw.regions r ON r.code = c.region_code
WHERE o.amount > 0;
