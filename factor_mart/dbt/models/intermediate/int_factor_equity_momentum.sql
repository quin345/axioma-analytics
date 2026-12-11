{%- set long = var('momentum_long_days') -%}
{%- set short = var('momentum_short_days') -%}
with px as (
    select obs_date, value as price, known_from
    from {{ ref('int_series_first_release') }}
    where series_id = 'URTH'
),

windowed as (
    select
        obs_date,
        price,
        lag(price)            over (order by obs_date) as price_1,
        lag(price, {{ short }}) over (order by obs_date) as price_short,
        lag(price, {{ long }})  over (order by obs_date) as price_long,
        -- a value built from a window is known once every price in the window is known
        max(known_from) over (order by obs_date rows between unbounded preceding and current row) as known_at
    from px
)

select 'global_equity' as factor, 'URTH' as instrument, obs_date as factor_date,
       price / price_1 - 1 as value, known_at
from windowed
where price_1 is not null

union all

-- 12-month minus 6-month cumulative return = P/P(-252) - P/P(-126)
select 'momentum', 'URTH', obs_date,
       price / price_long - price / price_short, known_at
from windowed
where price_long is not null
