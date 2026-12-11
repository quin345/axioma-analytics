with y10 as (select obs_date, value, known_from from {{ ref('int_series_first_release') }} where series_id = 'DGS10'),
     y2  as (select obs_date, value, known_from from {{ ref('int_series_first_release') }} where series_id = 'DGS2')

select
    'yield_curve_slope'                                                 as factor,
    'UST10Y-2Y'                                                         as instrument,
    y10.obs_date                                                        as factor_date,
    y10.value - y2.value                                                as value,
    case when y10.known_from > y2.known_from then y10.known_from else y2.known_from end as known_at
from y10
join y2 using (obs_date)
