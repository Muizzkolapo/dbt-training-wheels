select
    customers.customer_id,
    customers.customer_name,
    countries.country_name
from {{ ref('stg_shop__customers') }} as customers
left join {{ ref('country_codes') }} as countries
    on customers.country_code = countries.country_code
