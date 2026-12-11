-- Recompute momentum straight from first-release prices that are at or before each date.
-- Catches a window that peeks forward (lead instead of lag) or the wrong lookback.
with px as (
    select obs_date, value, row_number() over (order by obs_date) as rn
    from {{ ref('int_series_first_release') }}
    where series_id = 'URTH'
),
m as (select factor_date, value from {{ ref('fct_factor_daily') }} where factor = 'momentum')
select m.factor_date, m.value, p0.value / pl.value - p0.value / ps.value as expected
from m
join px p0 on p0.obs_date = m.factor_date
join px pl on pl.rn = p0.rn - {{ var('momentum_long_days') }}
join px ps on ps.rn = p0.rn - {{ var('momentum_short_days') }}
where abs(m.value - (p0.value / pl.value - p0.value / ps.value)) > 1e-9
