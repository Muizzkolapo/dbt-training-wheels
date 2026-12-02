select
    orders.order_id,
    orders.customer_id,
    customers.customer_name,
    orders.ordered_at,
    orders.amount
from {{ ref('stg_shop__orders') }} as orders
left join {{ ref('stg_shop__customers') }} as customers
    on orders.customer_id = customers.customer_id
