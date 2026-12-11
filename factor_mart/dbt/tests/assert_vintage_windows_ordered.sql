-- A later vintage must start after the one it replaces, or a backtest could see two values at once.
select * from {{ ref('int_series_vintages') }}
where known_to is not null and known_to <= known_from
