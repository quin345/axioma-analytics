{#
  Every version of every observation, with the window in which it was the known value.
  - The first vintage counts as known from its assumed publication time (obs_date + publication_lag_days at
    publish_hour_utc, from the series catalog), or from when it was fetched if that was earlier.
    This lets a history loaded today be used in a backtest as of its own dates.
  - A revision counts as known only from when it was fetched: the loader saw it then, not before.
#}
with obs as (
    select o.*, c.publication_lag_days, c.publish_hour_utc
    from {{ ref('stg_observations') }} o
    join {{ ref('series_catalog') }} c using (source, series_id)
),

changed as (
    select *, lag(value) over (partition by series_id, obs_date order by fetched_at) as prev_value
    from obs
),

vintages as (
    select
        source, series_id, obs_date, value, fetched_at, landing_file,
        row_number() over (partition by series_id, obs_date order by fetched_at) as vintage_no,
        {{ dbt.dateadd('hour', 'publish_hour_utc',
                       dbt.dateadd('day', 'publication_lag_days', 'obs_date')) }} as published_at
    from changed
    where prev_value is null or prev_value <> value
),

windows as (
    select
        *,
        case when vintage_no = 1 and published_at < fetched_at then cast(published_at as timestamp)
             else fetched_at end as known_from
    from vintages
)

select
    source, series_id, obs_date, value, vintage_no, fetched_at, landing_file, known_from,
    lead(known_from) over (partition by series_id, obs_date order by vintage_no) as known_to
from windows
