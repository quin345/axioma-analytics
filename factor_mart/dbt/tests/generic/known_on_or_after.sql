{# No look-ahead: a value cannot be known before the day it describes. #}
{% test known_on_or_after(model, column_name, date_column) %}
select *
from {{ model }}
where {{ column_name }} < cast({{ date_column }} as timestamp)
{% endtest %}
