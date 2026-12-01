"""Read-only admin dashboard of this account's Binance Dual Investment positions (admin_app/dual_positions.py).
The only action is Refresh (re-reads the positions); nothing here subscribes, settles or transfers."""
from __future__ import annotations

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin - dual investment positions</title>
<body style="font-family:sans-serif;max-width:96rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


def view(res: dict | None) -> dict:
    """Template context: summary and rows of the cached read (empty when not loaded)."""
    return dict(res=res, rows=res["rows"] if res else [], s=res["summary"] if res else None)


PAGE_HTML = _page("""<h1>Binance Dual Investment - my positions</h1>
<p>Positions of this account (signed read of the Binance API). Read-only: nothing is subscribed, settled or moved here.
APR is shown as the reported decimal x 100 (annual %). Est. interest = amount x APR x days / 365. Realised interest
= settle amount - subscribed amount, for settled positions not exercised (settled in the invest coin).</p>
<form method="post" action="/admin/dual-investment/positions/refresh" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>Refresh</button></form>
{% if not res %}<p>Not loaded yet; press Refresh.</p>{% if error %}<p style="color:#b00">{{ error }}</p>{% endif %}
{% else %}
<p>Generated {{ res.generated_utc }} UTC | {{ s.count }} positions</p>
{% if error %}<p style="color:#b00">Last refresh failed: {{ error }} (showing the previous read)</p>{% endif %}
<table border="1" cellpadding="6">
<tr><th>Invested, all</th><th>Active (purchased, not yet settled)</th><th>Settled</th><th>Est. interest (all)</th>
<th>Realised interest (settled, not exercised)</th><th>Settled: exercised / not exercised</th><th>Weighted APR % (by amount)</th></tr>
<tr><td>{{ "%.2f"|format(s.invested_total) }} USDT</td><td>{{ "%.2f"|format(s.invested_active) }} USDT</td>
<td>{{ "%.2f"|format(s.invested_settled) }} USDT</td><td>{{ "%.4f"|format(s.est_interest) }} USDT</td>
<td>{{ "%.4f"|format(s.realised_interest) }} USDT</td><td>{{ s.exercised }} / {{ s.not_exercised }}</td>
<td>{% if s.weighted_apr_pct is not none %}{{ "%.2f"|format(s.weighted_apr_pct) }}{% else %}-{% endif %}</td></tr>
</table>
<p><b>By status:</b> {% for k, n in s.by_status.items() %}{{ k }} {{ n }}{% if not loop.last %} | {% endif %}{% endfor %}
&nbsp;&nbsp;<b>By invest coin:</b> {% for k, n in s.by_invest.items() %}{{ k }} {{ "%.2f"|format(n) }}{% if not loop.last %} | {% endif %}{% endfor %}
&nbsp;&nbsp;<b>By target coin:</b> {% for k, n in s.by_target.items() %}{{ k }} {{ "%.2f"|format(n) }}{% if not loop.last %} | {% endif %}{% endfor %}</p>
<table border="1" cellpadding="4"><tr><th>Status</th><th>Type</th><th>Invest</th><th>Amount</th><th>Target</th><th>Strike</th>
<th>APR %</th><th>Days</th><th>Est. interest</th><th>Exercised</th><th>Settle price</th><th>Settle amount</th><th>Realised USDT</th>
<th>Subscribed UTC</th><th>Purchase end UTC</th><th>Settle UTC</th><th>Id</th></tr>
{% for r in rows %}<tr><td>{{ r.status }}</td><td>{{ r.optionType }}</td><td>{{ r.investCoin }}</td>
<td>{{ "%.2f"|format(r.amount) if r.amount is not none else "" }}</td><td>{{ r.exercisedCoin }}</td><td>{{ r.strike }}</td>
<td>{{ "%.2f"|format(r.apr_pct) if r.apr_pct is not none else "" }}</td><td>{{ r.duration_days }}</td>
<td>{{ "%.4f"|format(r.est_interest) if r.est_interest is not none else "" }}</td>
<td>{% if r.exercised is none %}{% else %}{{ "yes" if r.exercised else "no" }}{% endif %}</td>
<td>{{ r.settle_price }}</td>
<td>{% if r.settle_amount is not none %}{{ "%.6f"|format(r.settle_amount) }} {{ r.settle_asset }}{% endif %}</td>
<td>{{ "%.4f"|format(r.realised_interest) if r.realised_interest is not none else "" }}</td>
<td>{{ r.subscription_utc }}</td><td>{{ r.purchase_end_utc }}</td><td>{{ r.settle_utc }}</td><td>{{ r.id }}</td></tr>{% endfor %}</table>
{% if not rows %}<p>No positions.</p>{% endif %}
{% endif %}
<p><a href="/admin/dual-investment">Dual Investment APR ranking</a> | <a href="/admin/">Dashboard</a></p>""")
