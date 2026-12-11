select
    source,
    series_id,
    cast(obs_date as date)        as obs_date,
    cast(value as double)         as value,
    cast(fetched_at as timestamp) as fetched_at,
    landing_file
from {{ source('raw', 'observations') }}
