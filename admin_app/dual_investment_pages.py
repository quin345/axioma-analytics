"""Read-only admin page of the Binance Dual Investment APR ranking (admin_app/dual_investment.py). The only action is
Refresh (re-reads the public listing); nothing here subscribes or places orders."""
from __future__ import annotations

import math
import re
from urllib.parse import urlencode

from admin_app.dual_investment import SHOW_TOP, SHOW_TOP_MAX, dedupe_strikes

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin - dual investment</title>
<body style="font-family:sans-serif;max-width:96rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


COIN_RE = re.compile(r"^[A-Z0-9]{1,20}$")


def _multi(args, name, ok) -> list[str]:
    """Repeated query param -> sorted unique upper-case values accepted by `ok` (empty and invalid ones dropped)."""
    out = {v.strip().upper() for v in args.getlist(name)}
    return sorted(v for v in out if v and ok(v))


def parse_filters(args) -> dict:
    """Query params -> filters; anything unknown or invalid is ignored (never raises). Accepted: optionType
    (repeatable, CALL|PUT), invest (repeatable, investCoin), target (repeatable, exercisedCoin), minapr (>= 0,
    percent), tenor (days, integer), show (top100; anything else means top 10), dedupe (1 = one listing per strike; anything else means off). The old single `coin` param is dropped."""
    try:
        minapr = float(args.get("minapr") or "")
        minapr = minapr if math.isfinite(minapr) and minapr >= 0 else None
    except ValueError:
        minapr = None
    try:
        tenor = int(args.get("tenor") or "")
    except ValueError:
        tenor = None
    return dict(optionType=_multi(args, "optionType", lambda v: v in ("CALL", "PUT")),
                invest=_multi(args, "invest", COIN_RE.match), target=_multi(args, "target", COIN_RE.match),
                minapr=minapr, tenor=tenor, show="top100" if args.get("show") == "top100" else "top10",
                dedupe="1" if "1" in args.getlist("dedupe") else "")


def choices(res: dict | None) -> tuple[list[str], list[str]]:
    """(invest coins, target coins) offered: those in the cached rows plus the coin universe of the last refresh."""
    rows = res["rows"] if res else []
    uni = set(res.get("universe_coins") or []) if res else set()
    return (sorted(uni | {r["investCoin"] for r in rows if r["investCoin"]}),
            sorted(uni | {r["exercisedCoin"] for r in rows if r["exercisedCoin"]}))


def fetch_selection(res: dict | None, f: dict) -> dict:
    """The filters with coins unknown to the cached result dropped (nothing is dropped before the first load)."""
    inv, tgt = choices(res)
    return dict(f, invest=[c for c in f["invest"] if c in inv] if inv else f["invest"],
                target=[c for c in f["target"] if c in tgt] if tgt else f["target"])


def view(res: dict | None, f: dict) -> dict:
    """Template context: filtered rows (ranks stay those of the full ranking), choices, counts and links."""
    rows = res["rows"] if res else []
    total = len(rows)
    removed = 0
    if f["dedupe"]:
        rows, removed = dedupe_strikes(rows)
    inv_choices, tgt_choices = choices(res)
    tenors = sorted({r["duration_days"] for r in rows if isinstance(r["duration_days"], int)})
    f = fetch_selection(res, f)
    if f["tenor"] not in tenors:
        f["tenor"] = None
    match = [r for r in rows
             if (not f["optionType"] or r["optionType"] in f["optionType"])
             and (not f["invest"] or r["investCoin"] in f["invest"])
             and (not f["target"] or r["exercisedCoin"] in f["target"])
             and (f["minapr"] is None or r["apr_pct"] >= f["minapr"])
             and (f["tenor"] is None or r["duration_days"] == f["tenor"])]

    q = {k: f[k] for k in ("optionType", "invest", "target", "minapr", "tenor", "dedupe") if f[k] not in ([], "", None)}

    def link(show):
        return "/admin/dual-investment?" + urlencode(dict(q, show=show), doseq=True)
    cap = SHOW_TOP_MAX if f["show"] == "top100" else SHOW_TOP
    return dict(f=f, invest_choices=inv_choices, target_choices=tgt_choices, tenors=tenors, total=total, duplicates_removed=removed,
                n_match=len(match), shown=match[:cap], link_top100=link("top100"), link_top10=link("top10"),
                top100=SHOW_TOP_MAX)


PAGE_HTML = _page("""<h1>Binance Dual Investment - APR ranking</h1>
<p>Purchasable listings (public Binance API) sorted by APR, ties by earlier settle date. Read-only: nothing is
subscribed or ordered here.</p>
<form method="post" action="/admin/dual-investment/refresh" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}">
{% for o in v.f.optionType %}<input type="hidden" name="optionType" value="{{ o }}">{% endfor %}
{% for c in v.f.invest %}<input type="hidden" name="invest" value="{{ c }}">{% endfor %}
{% for c in v.f.target %}<input type="hidden" name="target" value="{{ c }}">{% endfor %}
<input type="hidden" name="show" value="{{ v.f.show }}">{% if v.f.dedupe %}<input type="hidden" name="dedupe" value="1">{% endif %}
<input type="hidden" name="tenor" value="{{ v.f.tenor if v.f.tenor is not none else '' }}">
<input type="hidden" name="minapr" value="{{ v.f.minapr if v.f.minapr is not none else '' }}">
<button>Refresh</button></form>
<small>(takes up to about a minute; fetches only the types, invest and target coins of the current selections)</small>
{% if not res %}<p>Not loaded yet; press Refresh.</p>{% else %}
<p>Generated {{ res.generated_utc }} UTC |
{% if res.partial %}<b style="color:#b00">PARTIAL</b>{% else %}complete{% endif %}: pairs {{ res.pairs_done }}/{{ res.pairs_total }} |
fetched for: type={{ res.fetched_for.optionType|join(",") or "any" }}, invest={{ res.fetched_for.invest|join(",") or "any" }}, target={{ res.fetched_for.target|join(",") or "any" }}
(tenor={{ res.fetched_for.tenor if res.fetched_for.tenor is not none else "any" }} and min APR={{ res.fetched_for.minapr if res.fetched_for.minapr is not none else "none" }} are applied to the result only) |
failures {{ res.failures }} | not purchasable (excluded) {{ res.excluded_not_purchasable }} | ranked {{ res.rows|length }}</p>
<form method="get" action="/admin/dual-investment">
Type <select name="optionType" multiple size="2">{% for o in ("CALL", "PUT") %}<option{% if o in v.f.optionType %} selected{% endif %}>{{ o }}</option>{% endfor %}</select>
Invest coin <select name="invest" multiple size="8">{% for c in v.invest_choices %}<option{% if c in v.f.invest %} selected{% endif %}>{{ c }}</option>{% endfor %}</select>
Target coin <select name="target" multiple size="8">{% for c in v.target_choices %}<option{% if c in v.f.target %} selected{% endif %}>{{ c }}</option>{% endfor %}</select>
<small>(none selected = any; Ctrl-click for several)</small>
Min APR % <input name="minapr" size="6" value="{{ v.f.minapr if v.f.minapr is not none else '' }}">
Tenor (days) <select name="tenor"><option value="">any</option>{% for t in v.tenors %}<option value="{{ t }}"{% if v.f.tenor == t %} selected{% endif %}>{{ t }}</option>{% endfor %}</select>
<label><input type="checkbox" name="dedupe" value="1"{% if v.f.dedupe %} checked{% endif %}> Only one listing per strike (keep highest APR)</label>
<input type="hidden" name="show" value="{{ v.f.show }}"><button>Apply</button> <a href="/admin/dual-investment">Clear</a></form>
<p>{{ v.n_match }} of {{ v.total }} listings match{% if v.f.dedupe %}; dedupe hid {{ v.duplicates_removed }}{% endif %}; showing top {{ v.shown|length }} of {{ v.n_match }} matching
{% if v.f.show == "top10" %}- <a href="{{ v.link_top100 }}">Show top {{ v.top100 }}</a>{% else %}- <a href="{{ v.link_top10 }}">Show top 10</a>{% endif %}.
<br><small>Rank # is the position in the full ranking{% if v.f.dedupe %} after dedupe (one listing per type, invest, target and strike, any expiry){% endif %}, not re-numbered after filtering.</small></p>
<table border="1" cellpadding="4"><tr><th>#</th><th>Type</th><th>Invest</th><th>Target</th><th>Strike</th><th>APR %</th>
<th>Days</th><th>Settle UTC</th><th>Min</th><th>Max</th><th>Purchase end UTC</th><th>Id</th></tr>
{% for r in v.shown %}<tr><td>{{ r.rank }}</td><td>{{ r.optionType }}</td><td>{{ r.investCoin }}</td><td>{{ r.exercisedCoin }}</td>
<td>{{ r.strikePrice }}</td><td>{{ "%.2f"|format(r.apr_pct) }}</td><td>{{ r.duration_days }}</td><td>{{ r.settle_utc }}</td>
<td>{{ r.minAmount }}</td><td>{{ r.maxAmount }}</td><td>{{ r.purchaseEnd_utc }}</td><td>{{ r.id }}</td></tr>{% endfor %}</table>
{% if not v.shown %}<p>No listings.</p>{% endif %}{% endif %}
<p><a href="/admin/dual-investment/positions">My Dual Investment positions</a> | <a href="/admin/">Dashboard</a></p>""")
