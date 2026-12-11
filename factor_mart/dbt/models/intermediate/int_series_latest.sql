-- The newest value of each observation, revisions applied. For dashboards, never for backtests.
select source, series_id, obs_date, value, known_from, vintage_no
from {{ ref('int_series_vintages') }}
where known_to is null
