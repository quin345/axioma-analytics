{#
  The one way a backtest should read the mart: every factor value that was known at `as_of` (a UTC timestamp
  literal such as '2024-06-28 21:00:00'), and nothing published later.
  Usage in a model or analysis:  select * from ({{ factors_as_of("'2024-06-28 21:00:00'") }})
#}
{% macro factors_as_of(as_of) -%}
    select factor, instrument, factor_date, value, known_at
    from {{ ref('fct_factor_daily') }}
    where known_at <= cast({{ as_of }} as timestamp)
{%- endmacro %}
