{{ config(materialized='table') }}
-- One row per factor, instrument and day. known_at: the earliest UTC time every input was public.
-- Backtests read this only through the factors_as_of() macro.
select factor, instrument, factor_date, value, known_at from {{ ref('int_factor_yield_curve') }}
union all
select factor, instrument, factor_date, value, known_at from {{ ref('int_factor_equity_momentum') }}
union all
select factor, instrument, factor_date, value, known_at from {{ ref('int_factor_carry') }}
