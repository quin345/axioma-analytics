"""Read-only admin page of the Binance Dual Investment APR ranking (admin_app/dual_investment.py). The only action is
Refresh (re-reads the public listing); nothing here subscribes or places orders."""
from __future__ import annotations

import math
from urllib.parse import urlencode

from admin_app.dual_investment import MAX_ROWS_SHOWN

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin - dual investment</title>
<body style="font-family:sans-serif;max-width:96rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


def parse_filters(args) -> dict:
    """Query params -> filters; anything unknown or invalid falls back to its default (never raises).
    Accepted: optionType (CALL|PUT), coin, minapr (>= 0, percent), tenor (days, integer)."""
    opt = (args.get("optionType") or "").upper()
    try:
        minapr = float(args.get("minapr") or "")
        minapr = minapr if math.isfinite(minapr) and minapr >= 0 else None
    except ValueError:
        minapr = None
    try:
        tenor = int(args.get("tenor") or "")
    except ValueError:
        tenor = None
    return dict(optionType=opt if opt in ("CALL", "PUT") else "", coin=(args.get("coin") or "").strip().upper()[:20],
                minapr=minapr, tenor=tenor)


def view(res: dict | None, f: dict) -> dict:
    """Template context: filtered rows (ranks stay those of the full ranking), choices, counts and links."""
    rows = res["rows"] if res else []
    coins = sorted({c for r in rows for c in (r["investCoin"], r["exercisedCoin"]) if c})
    tenors = sorted({r["duration_days"] for r in rows if isinstance(r["duration_days"], int)})
    f = dict(f)
    if f["coin"] not in coins:
        f["coin"] = ""
    if f["tenor"] not in tenors:
        f["tenor"] = None
    match = [r for r in rows
             if (not f["optionType"] or r["optionType"] == f["optionType"])
             and (not f["coin"] or f["coin"] in (r["investCoin"], r["exercisedCoin"]))
             and (f["minapr"] is None or r["apr_pct"] >= f["minapr"])
             and (f["tenor"] is None or r["duration_days"] == f["tenor"])]

    return dict(f=f, coins=coins, tenors=tenors, total=len(rows), n_match=len(match), shown=match[:MAX_ROWS_SHOWN],
                cap=MAX_ROWS_SHOWN)


PAGE_HTML = _page("""<h1>Binance Dual Investment - APR ranking</h1>
<p>Purchasable listings (public Binance API) sorted by APR, ties by earlier settle date. Read-only: nothing is
subscribed or ordered here.</p>
<form method="post" action="/admin/dual-investment/refresh" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="optionType" value="{{ v.f.optionType }}"><input type="hidden" name="coin" value="{{ v.f.coin }}">
<input type="hidden" name="tenor" value="{{ v.f.tenor if v.f.tenor is not none else '' }}">
<input type="hidden" name="minapr" value="{{ v.f.minapr if v.f.minapr is not none else '' }}">
<button>Refresh</button></form>
<small>(takes up to about a minute; fetches only the type and coin of the current filters)</small>
{% if not res %}<p>Not loaded yet; press Refresh.</p>{% else %}
<p>Generated {{ res.generated_utc }} UTC |
{% if res.partial %}<b style="color:#b00">PARTIAL</b>{% else %}complete{% endif %}: pairs {{ res.pairs_done }}/{{ res.pairs_total }} |
fetched for: type={{ res.fetched_for.optionType or "any" }}, coin={{ res.fetched_for.coin or "any" }}
(tenor={{ res.fetched_for.tenor if res.fetched_for.tenor is not none else "any" }} and min APR={{ res.fetched_for.minapr if res.fetched_for.minapr is not none else "none" }} are applied to the result only) |
failures {{ res.failures }} | not purchasable (excluded) {{ res.excluded_not_purchasable }} | ranked {{ res.rows|length }}</p>
<form method="get" action="/admin/dual-investment">
Type <select name="optionType"><option value="">any</option>{% for o in ("CALL", "PUT") %}<option{% if v.f.optionType == o %} selected{% endif %}>{{ o }}</option>{% endfor %}</select>
Coin <select name="coin"><option value="">any</option>{% for c in v.coins %}<option{% if v.f.coin == c %} selected{% endif %}>{{ c }}</option>{% endfor %}</select>
Min APR % <input name="minapr" size="6" value="{{ v.f.minapr if v.f.minapr is not none else '' }}">
Tenor (days) <select name="tenor"><option value="">any</option>{% for t in v.tenors %}<option value="{{ t }}"{% if v.f.tenor == t %} selected{% endif %}>{{ t }}</option>{% endfor %}</select>
<button>Apply</button> <a href="/admin/dual-investment">Clear</a></form>
<p>{{ v.n_match }} of {{ v.total }} listings match; showing top {{ v.shown|length }} of {{ v.n_match }} matching (cap {{ v.cap }}).
<br><small>Rank # is the position in the full ranking, not re-numbered after filtering.</small></p>
{% if res.truncated_pairs %}<p><b>Note:</b> {{ res.truncated_pairs }} requests had more listings than the 100 fetched (one batch per request, no
pagination, the API order is not by APR), so some higher-APR listings may be missing.</p>{% endif %}
<table border="1" cellpadding="4"><tr><th>#</th><th>Type</th><th>Invest</th><th>Target</th><th>Strike</th><th>APR %</th>
<th>Days</th><th>Settle UTC</th><th>Min</th><th>Max</th><th>Purchase end UTC</th><th>Id</th></tr>
{% for r in v.shown %}<tr><td>{{ r.rank }}</td><td>{{ r.optionType }}</td><td>{{ r.investCoin }}</td><td>{{ r.exercisedCoin }}</td>
<td>{{ r.strikePrice }}</td><td>{{ "%.2f"|format(r.apr_pct) }}</td><td>{{ r.duration_days }}</td><td>{{ r.settle_utc }}</td>
<td>{{ r.minAmount }}</td><td>{{ r.maxAmount }}</td><td>{{ r.purchaseEnd_utc }}</td><td>{{ r.id }}</td></tr>{% endfor %}</table>
{% if not v.shown %}<p>No listings.</p>{% endif %}{% endif %}
<p><a href="/admin/">Dashboard</a></p>""")
