{#
  3-month forward from spot and overnight rates (covered interest parity, simple interest):
      F = S * (1 + r_quote * T / basis_quote) / (1 + r_base * T / basis_base)
  carry = (S / F - 1) * 365 / T, about r_base - r_quote: what holding the base currency earns per year.
  Each currency's rate is the latest one published on or before the spot date, at most
  rate_max_staleness_days old (rates and FX have different holidays).
#}
{%- set tenor = var('carry_tenor_days') -%}
{%- set stale = var('rate_max_staleness_days') -%}
with spot as (
    select p.pair, p.base_ccy, p.quote_ccy, f.obs_date, f.value as spot, f.known_from
    from {{ ref('fx_pairs') }} p
    join {{ ref('int_series_first_release') }} f on f.series_id = p.spot_series_id
),

rates as (
    select c.currency, c.day_count_basis, f.obs_date, f.value / 100.0 as rate, f.known_from
    from {{ ref('int_series_first_release') }} f
    join {{ ref('series_catalog') }} c using (source, series_id)
    where c.day_count_basis is not null
),

{% for side in ['base', 'quote'] %}
{{ side }}_rate as (
    select s.pair, s.obs_date, r.rate, r.day_count_basis, r.known_from
    from spot s
    join rates r
      on r.currency = s.{{ side }}_ccy
     and r.obs_date <= s.obs_date
     and r.obs_date >= {{ dbt.dateadd('day', -stale, 's.obs_date') }}
    qualify row_number() over (partition by s.pair, s.obs_date order by r.obs_date desc) = 1
),
{% endfor %}

fwd as (
    select
        s.pair, s.obs_date, s.spot,
        s.spot * (1 + q.rate * {{ tenor }} / q.day_count_basis)
               / (1 + b.rate * {{ tenor }} / b.day_count_basis) as fwd_3m,
        greatest(s.known_from, b.known_from, q.known_from)     as known_at
    from spot s
    join base_rate b on b.pair = s.pair and b.obs_date = s.obs_date
    join quote_rate q on q.pair = s.pair and q.obs_date = s.obs_date
)

select 'carry' as factor, pair as instrument, obs_date as factor_date,
       (spot / fwd_3m - 1) * 365.0 / {{ tenor }} as value, known_at
from fwd
