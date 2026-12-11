-- Each catalog factor has rows after a build; an empty factor means an input series is missing.
select factor from {{ ref('dim_factor_lineage') }} where row_count = 0
