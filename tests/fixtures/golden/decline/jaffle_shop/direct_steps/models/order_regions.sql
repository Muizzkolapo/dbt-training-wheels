-- Orders with the name and region of the customer

SELECT
  o.id,
  o.amount,
  c.name,
  r.region_name
FROM {{ source('raw', 'orders') }} AS o
JOIN {{ source('raw', 'customers') }} AS c
  ON c.id = o.customer_id
JOIN {{ source('raw', 'regions') }} AS r
  ON r.code = c.region_code
WHERE
  o.amount > 0
