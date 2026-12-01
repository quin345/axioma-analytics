"""Read-only admin page of the Binance Dual Investment APR ranking (admin_app/dual_investment.py). The only action is
Refresh (re-reads the public listing); nothing here subscribes or places orders."""
from __future__ import annotations

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin - dual investment</title>
<body style="font-family:sans-serif;max-width:96rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


PAGE_HTML = _page("""<h1>Binance Dual Investment - APR ranking</h1>
<p>Purchasable listings (public Binance API) sorted by APR, ties by earlier settle date. Read-only: nothing is
subscribed or ordered here.</p>
<form method="post" action="/admin/dual-investment/refresh" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>Refresh</button></form>
<small>(takes up to about a minute)</small>
{% if not res %}<p>Not loaded yet; press Refresh.</p>{% else %}
<p>Generated {{ res.generated_utc }} UTC |
{% if res.partial %}<b style="color:#b00">PARTIAL</b>{% else %}complete{% endif %}: pairs {{ res.pairs_done }}/{{ res.pairs_total }} |
failures {{ res.failures }} | not purchasable (excluded) {{ res.excluded_not_purchasable }} | ranked {{ res.rows|length }}</p>
<table border="1" cellpadding="4"><tr><th>#</th><th>Type</th><th>Invest</th><th>Target</th><th>Strike</th><th>APR %</th>
<th>Days</th><th>Settle UTC</th><th>Min</th><th>Max</th><th>Purchase end UTC</th><th>Id</th></tr>
{% for r in res.rows %}<tr><td>{{ r.rank }}</td><td>{{ r.optionType }}</td><td>{{ r.investCoin }}</td><td>{{ r.exercisedCoin }}</td>
<td>{{ r.strikePrice }}</td><td>{{ "%.2f"|format(r.apr_pct) }}</td><td>{{ r.duration_days }}</td><td>{{ r.settle_utc }}</td>
<td>{{ r.minAmount }}</td><td>{{ r.maxAmount }}</td><td>{{ r.purchaseEnd_utc }}</td><td>{{ r.id }}</td></tr>{% endfor %}</table>
{% if not res.rows %}<p>No purchasable listings.</p>{% endif %}{% endif %}
<p><a href="/admin/">Dashboard</a></p>""")
