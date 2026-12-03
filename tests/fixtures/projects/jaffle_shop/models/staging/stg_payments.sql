select id as payment_id, order_id from {{ source('jaffle_shop', 'raw_payments') }}
