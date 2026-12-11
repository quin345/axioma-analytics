-- The value as first published: what a backtest on that day could actually have used.
select source, series_id, obs_date, value, known_from
from {{ ref('int_series_vintages') }}
where vintage_no = 1
