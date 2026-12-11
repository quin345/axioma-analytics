{% test within_range(model, column_name, min_value, max_value, row_filter=None) %}
select *
from {{ model }}
where ({{ column_name }} < {{ min_value }} or {{ column_name }} > {{ max_value }})
{% if row_filter %} and {{ row_filter }}{% endif %}
{% endtest %}
