"""Read-only admin dashboard of this account's Binance Dual Investment positions (admin_app/dual_positions.py).
The only action is Refresh (re-reads the positions); nothing here subscribes, settles or transfers."""
from __future__ import annotations

from urllib.parse import urlencode

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin - dual investment positions</title>
<body style="font-family:sans-serif;max-width:96rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


import re

from admin_app import dual_positions as dp

COIN_RE = re.compile(r"^[A-Z0-9]{1,20}$")
STATUS = {"active": dp.ACTIVE, "settled": dp.SETTLED}
EXERCISED = {"yes": True, "no": False}


def _multi(args, name, ok) -> list[str]:
    """Repeated query param -> sorted unique upper-case values accepted by `ok` (empty and invalid ones dropped)."""
    out = {v.strip().upper() for v in args.getlist(name)}
    return sorted(v for v in out if v and ok(v))


def parse_filters(args) -> dict:
    """Query params -> filters; anything unknown or invalid is ignored (never raises).
    status: active | settled (anything else = all); optionType: CALL | PUT (repeatable); invest / target: coins
    (repeatable); exercised: yes | no (anything else = all; active positions have no outcome, so they only match "all")."""
    return dict(status=args.get("status") if args.get("status") in STATUS else "",
                optionType=_multi(args, "optionType", lambda v: v in ("CALL", "PUT")),
                invest=_multi(args, "invest", COIN_RE.match), target=_multi(args, "target", COIN_RE.match),
                exercised=args.get("exercised") if args.get("exercised") in EXERCISED else "")


def choices(res: dict | None) -> tuple[list[str], list[str]]:
    """(invest coins, target coins) present in the cached positions."""
    rows = res["rows"] if res else []
    return sorted({r["investCoin"] for r in rows if r["investCoin"]}), sorted({r["exercisedCoin"] for r in rows if r["exercisedCoin"]})


def _keep(r: dict, f: dict) -> bool:
    if f["status"] and r["status"] not in STATUS[f["status"]]:
        return False
    if f["optionType"] and r["optionType"] not in f["optionType"]:
        return False
    if f["invest"] and r["investCoin"] not in f["invest"]:
        return False
    if f["target"] and r["exercisedCoin"] not in f["target"]:
        return False
    if f["exercised"] and r["exercised"] is not EXERCISED[f["exercised"]]:
        return False
    return True


def fmt_amount(v) -> str:
    """Amount with as many decimals as it needs (at least 2, at most 8, trailing zeros dropped):
    100 -> "100.00", 0.06 -> "0.06", 0.0612 -> "0.0612", 0.00123456 -> "0.00123456"."""
    if v is None:
        return ""
    s = f"{float(v):.8f}".rstrip("0")
    head, _, tail = s.partition(".")
    return f"{head}.{tail.ljust(2, '0')}"


def view(res: dict | None, f: dict | None = None) -> dict:
    """Template context: rows and summary after the filters (the summary is over the filtered rows only), the
    counts before and after, and the choices offered by the cached read (empty when not loaded)."""
    f = f or parse_filters({})
    all_rows = res["rows"] if res else []
    rows = [r for r in all_rows if _keep(r, f)]
    inv, tgt = choices(res)
    return dict(res=res, rows=rows, s=dp.summarise(rows) if res else None, f=f, total=len(all_rows), fmt=fmt_amount,
                n_shown=len(rows), invest_choices=inv, target_choices=tgt,
                q=urlencode({k: v for k, v in dict(status=f["status"], optionType=f["optionType"], invest=f["invest"],
                                                  target=f["target"], exercised=f["exercised"]).items() if v}, doseq=True))


PAGE_HTML = _page("""<h1>Binance Dual Investment - my positions</h1>
<p>Positions of this account (signed read of the Binance API). Read-only: nothing is subscribed, settled or moved here.
APR is shown as the reported decimal x 100 (annual %). Est. interest = amount x APR x days / 365. Realised interest
= settle amount - subscribed amount, for settled positions not exercised (settled in the invest coin).</p>
<form method="get" action="/admin/dual-investment/positions">
Status <select name="status"><option value="">all</option>
<option value="active"{% if v.f.status == "active" %} selected{% endif %}>active (not yet settled)</option>
<option value="settled"{% if v.f.status == "settled" %} selected{% endif %}>settled</option></select>
Type <select name="optionType" multiple size="2">{% for o in ("CALL", "PUT") %}<option{% if o in v.f.optionType %} selected{% endif %}>{{ o }}</option>{% endfor %}</select>
Invest coin <select name="invest" multiple size="4">{% for c in v.invest_choices %}<option{% if c in v.f.invest %} selected{% endif %}>{{ c }}</option>{% endfor %}</select>
Target coin <select name="target" multiple size="4">{% for c in v.target_choices %}<option{% if c in v.f.target %} selected{% endif %}>{{ c }}</option>{% endfor %}</select>
Exercised <select name="exercised"><option value="">all</option>
<option value="yes"{% if v.f.exercised == "yes" %} selected{% endif %}>yes</option>
<option value="no"{% if v.f.exercised == "no" %} selected{% endif %}>no</option></select>
<small>(none selected = all; Ctrl-click for several; "exercised" only matches settled positions)</small>
<button>Apply</button> <a href="/admin/dual-investment/positions">Clear</a></form>
<p>Showing {{ v.n_shown }} of {{ v.total }} positions{% if v.f.status or v.f.optionType or v.f.invest or v.f.target or v.f.exercised %} (filtered; summary below is for the filtered positions){% endif %}.</p>
<form method="post" action="/admin/dual-investment/positions/refresh" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="q" value="{{ v.q }}"><button>Refresh</button></form>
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
&nbsp;&nbsp;<b>By invest coin:</b> {% for k, n in s.by_invest.items() %}{{ k }} {{ fmt(n) }}{% if not loop.last %} | {% endif %}{% endfor %}
&nbsp;&nbsp;<b>By target coin:</b> {% for k, n in s.by_target.items() %}{{ k }} {{ fmt(n) }}{% if not loop.last %} | {% endif %}{% endfor %}</p>
<table border="1" cellpadding="4"><tr><th>Status</th><th>Type</th><th>Invest</th><th>Amount</th><th>Target</th><th>Strike</th>
<th>APR %</th><th>Days</th><th>Est. interest</th><th>Exercised</th><th>Settle price</th><th>Settle amount</th><th>Realised USDT</th>
<th>Subscribed UTC</th><th>Purchase end UTC</th><th>Settle UTC</th><th>Id</th></tr>
{% for r in rows %}<tr><td>{{ r.status }}</td><td>{{ r.optionType }}</td><td>{{ r.investCoin }}</td>
<td>{{ fmt(r.amount) }}</td><td>{{ r.exercisedCoin }}</td><td>{{ r.strike }}</td>
<td>{{ "%.2f"|format(r.apr_pct) if r.apr_pct is not none else "" }}</td><td>{{ r.duration_days }}</td>
<td>{{ "%.4f"|format(r.est_interest) if r.est_interest is not none else "" }}</td>
<td>{% if r.exercised is none %}{% else %}{{ "yes" if r.exercised else "no" }}{% endif %}</td>
<td>{{ r.settle_price }}</td>
<td>{% if r.settle_amount is not none %}{{ fmt(r.settle_amount) }} {{ r.settle_asset }}{% endif %}</td>
<td>{{ "%.4f"|format(r.realised_interest) if r.realised_interest is not none else "" }}</td>
<td>{{ r.subscription_utc }}</td><td>{{ r.purchase_end_utc }}</td><td>{{ r.settle_utc }}</td><td>{{ r.id }}</td></tr>{% endfor %}</table>
{% if not rows %}<p>No positions.</p>{% endif %}
{% endif %}
<p><a href="/admin/dual-investment">Dual Investment APR ranking</a> | <a href="/admin/">Dashboard</a></p>""")
