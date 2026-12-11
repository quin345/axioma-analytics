-- What each factor is, which inputs and model produce it, and what the last build holds.
select
    c.factor, c.definition, c.inputs, c.model,
    min(f.factor_date) as first_date,
    max(f.factor_date) as last_date,
    count(f.factor_date) as row_count,
    max(f.known_at)    as last_known_at,
    (select max(fetched_at) from {{ ref('stg_observations') }}) as last_raw_fetch,
    current_timestamp  as built_at
from {{ ref('factor_catalog') }} c
left join {{ ref('fct_factor_daily') }} f using (factor)
group by c.factor, c.definition, c.inputs, c.model
