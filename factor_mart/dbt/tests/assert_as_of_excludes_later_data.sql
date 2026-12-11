-- factors_as_of() on a fixed date must return nothing dated after it and nothing published after it.
with snap as ({{ factors_as_of("'2020-06-30 23:59:59'") }})
select * from snap
where factor_date > cast('2020-06-30' as date)
   or known_at > cast('2020-06-30 23:59:59' as timestamp)
