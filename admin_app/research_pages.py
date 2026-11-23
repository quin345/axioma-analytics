"""Read-only pages of the research strategy catalog (research/strategy_catalog/, written by the 1-minute strategy
factory). Nothing here writes, deploys or runs anything; deploying an artifact (strategy.toml) is the deploy page.
Names are matched against the folder pattern and resolved inside the catalog dir only."""
from __future__ import annotations

import json
import os
import re

NAME_RE = re.compile(r"^[A-Z0-9]{3,20}-[A-Za-z0-9][A-Za-z0-9-]{0,60}$")
DEFAULT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "research", "strategy_catalog")
SEGMENTS = ("discovery", "validation", "test", "test_fee_5bp")
KNOWN = {"name", "symbol", "strat_name", "run_id", "created_utc", "git_commit", "dry_run", "prereg", "data",
         "hypotheses", "top3", "test_ic", "strategy", "backtest", "verdict", "deployability", "runtime_s",
         "selection_notes"}

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin - research</title>
<body style="font-family:sans-serif;max-width:84rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


LIST_HTML = _page("""<h1>Research strategy catalog</h1>
<p>Research runs of the 1-minute strategy factory under pre-registration sf1m-v1.1. Every strategy is an artifact
(strategy.toml) with deploy status DEPLOYABLE for a forward test or discretionary use, on the artifacts page. The
research verdict (grey) and the bot gaps are the research outcome, shown to inform you; they never block a deploy.
This page is read-only.</p>
<table border="1" cellpadding="5"><tr><th>Name</th><th>Symbol</th><th>Run</th><th>Deploy status</th><th>Research verdict</th><th>Primary cost path</th>
<th>Test trades</th><th>Test net bp/trade</th><th>Top 3 (role)</th><th>Bot gaps</th></tr>
{% for r in rows %}<tr><td><a href="/admin/research/{{ r.name }}">{{ r.name }}</a></td><td>{{ r.symbol }}</td>
<td>{{ r.run_id }}<br><small>{{ r.created_utc }}</small></td>
<td><b style="{{ deploy_style }}">{{ deploy_status }}</b><br><small>{{ deploy_purpose }}</small></td>
<td style="{{ r.style }}">{{ r.grade }}</td><td>{{ r.primary_path }}</td><td>{{ r.test_trades }}</td>
<td>{{ r.net }}</td><td>{{ r.top3 }}</td><td>{{ r.bot_gaps }}</td></tr>{% endfor %}</table>
{% if not rows %}<p>No strategies in the catalog.</p>{% endif %}
<p><a href="/admin/catalog">Strategy artifacts (deploy)</a> | <a href="/admin/">Dashboard</a></p>""")

DETAIL_HTML = _page("""<h1>{{ name }}</h1>
<p><b style="{{ deploy_style }}">{{ deploy_status }}</b> <small>{{ deploy_purpose }}</small>
<span style="{{ style }}">research verdict: {{ grade }}</span> - read-only research card.
<a href="/admin/deploy?strategy={{ name }}">Deploy this artifact...</a> (your decision; the verdict does not block it).</p>
<h2>Run</h2>
<table border="1" cellpadding="4">{% for k, v in run %}<tr><th align="left">{{ k }}</th><td>{{ v }}</td></tr>{% endfor %}</table>
<h2>Data window</h2>
<table border="1" cellpadding="4">{% for k, v in data %}<tr><th align="left">{{ k }}</th><td>{{ v }}</td></tr>{% endfor %}</table>
<h2>Research verdict</h2>
<p><span style="{{ style }}">{{ grade }}</span> (primary path {{ primary_path }}; this is the research outcome, not the deploy status)</p>
<ul>{% for x in reasons %}<li>{{ x }}</li>{% endfor %}</ul>
<h2>Bot gaps ({{ gaps|length }}, information only)</h2>
{% if gaps %}<ul>{% for g in gaps %}<li>{{ g }}</li>{% endfor %}</ul>{% else %}<p>None.</p>{% endif %}
<h2>Top 3 and roles</h2>
<table border="1" cellpadding="4"><tr><th>Rank</th><th>Key</th><th>Name</th><th>Role</th><th>Feature</th><th>Horizon</th>
<th>Discovery IC / t</th><th>Validation IC / t</th><th>Test IC / t</th></tr>
{% for p in top3 %}<tr><td>{{ p.rank }}</td><td>{{ p.key }}</td><td>{{ p.name }}</td><td>{{ p.role }}</td><td>{{ p.feature }}</td>
<td>{{ p.horizon }}</td><td>{{ p.disc }}</td><td>{{ p.val }}</td><td>{{ p.test }}</td></tr>{% endfor %}</table>
<h2>Parameters</h2>
<table border="1" cellpadding="4">{% for k, v in params %}<tr><th align="left">{{ k }}</th><td>{{ v }}</td></tr>{% endfor %}</table>
<h2>Backtest</h2>
{% for path, segs in backtest %}<h3>Cost path {{ path }}{% if path == primary_path %} (primary){% endif %}</h3>
<table border="1" cellpadding="4"><tr><th>Segment</th><th>Trades</th><th>Days</th><th>Gross bp</th><th>Cost bp</th><th>Net bp/trade</th>
<th>90% CI net bp</th><th>Hit rate</th><th>Stops share</th><th>Trades/day</th><th>Total net bp</th><th>Max DD bp</th></tr>
{% for s, m in segs %}<tr><td>{{ s }}</td><td>{{ m.trades }}</td><td>{{ m.days }}</td><td>{{ m.gross }}</td><td>{{ m.cost }}</td>
<td>{{ m.net }}</td><td>{{ m.ci }}</td><td>{{ m.hit }}</td><td>{{ m.stops }}</td><td>{{ m.tpd }}</td><td>{{ m.total }}</td><td>{{ m.dd }}</td></tr>{% endfor %}</table>
{% endfor %}
<h2>Hypotheses ({{ hyps|length }})</h2>
<table border="1" cellpadding="4"><tr><th>Key</th><th>Name</th><th>Family</th><th>Tier</th><th>Status</th><th>Best h</th>
<th>Discovery IC / t</th><th>Validation IC / t</th><th>Test IC / t</th><th>q</th><th>Passed (disc / val)</th></tr>
{% for h in hyps %}<tr><td>{{ h.key }}</td><td>{{ h.name }}</td><td>{{ h.family }}</td><td>{{ h.tier }}</td><td>{{ h.status }}</td>
<td>{{ h.h }}</td><td>{{ h.disc }}</td><td>{{ h.val }}</td><td>{{ h.test }}</td><td>{{ h.q }}</td><td>{{ h.passed }}</td></tr>{% endfor %}</table>
{% if extra %}<h2>Other fields</h2><pre>{{ extra }}</pre>{% endif %}
<h2>strategy.toml (the deploy artifact)</h2>
{% if stub is none %}<p>Not present.</p>{% else %}<pre>{{ stub }}</pre>{% endif %}
<p><a href="/admin/research">Back to the research catalog</a> | <a href="/admin/">Dashboard</a></p>""")


DEPLOY_STATUS = "DEPLOYABLE"                     # every artifact; the research verdict never changes it
DEPLOY_PURPOSE = "forward test / discretionary"
DEPLOY_STYLE = "color:#fff;background:#1a7f37;padding:1px 6px"
VERDICT_STYLE = "color:#333;background:#e6e6e6;padding:1px 6px"   # neutral: the research verdict is information


def verdict_label(grade: str) -> str:
    """A card grade as a research-verdict wording (same mapping as research/strategy_factory/deploy.py)."""
    g = str(grade or "")
    return "no edge after costs" if g.upper().startswith("NOT") else g.lower() or "-"


def grade_style(grade: str) -> str:
    return VERDICT_STYLE


def num(x, nd: int = 2) -> str:
    if x is None:
        return "-"
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return str(x)
    if isinstance(x, int):
        return str(x)
    if x != 0 and abs(x) < 10 ** -nd:
        return f"{x:.2e}"
    return f"{x:.{nd}f}"


def ic_t(d: dict | None, ic: str = "pic", t: str = "t") -> str:
    if not d:
        return "-"
    return f"{num(d.get(ic), 4)} / {num(d.get(t), 1)}"


def catalog_root(path) -> str:
    return os.path.realpath(path or DEFAULT_DIR)


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_rows(root: str) -> list[dict]:
    idx = _load(os.path.join(root, "index.json"))
    rows = []
    for r in idx if isinstance(idx, list) else []:
        if not isinstance(r, dict) or not NAME_RE.match(str(r.get("name", ""))):
            continue
        rows.append(dict(name=r["name"], symbol=r.get("symbol", "-"), run_id=r.get("run_id", "-"),
                         created_utc=r.get("created_utc", ""), grade=verdict_label(r.get("grade", "-")),
                         style=VERDICT_STYLE, primary_path=r.get("primary_path", "-"),
                         test_trades=num(r.get("test_trades")), net=num(r.get("test_net_bp")),
                         top3=", ".join(str(x) for x in r.get("top3") or []) or "-",
                         bot_gaps=num(r.get("bot_gaps"))))
    return rows


def load_card(root: str, name: str):
    """(card dict, stub text or None) of a catalog folder, or None for a bad name or a missing folder."""
    if not NAME_RE.match(name or ""):
        return None
    d = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(d) != root or not os.path.isdir(d):
        return None
    card = _load(os.path.join(d, "card.json"))
    if not isinstance(card, dict):
        return None
    try:
        with open(os.path.join(d, "strategy.toml"), encoding="utf-8") as f:
            stub = f.read()
    except OSError:
        stub = None
    return card, stub


def _kv(d) -> list:
    out = []
    for k, v in (d or {}).items():
        out.append((k, json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else str(v)))
    return out


def detail_context(name: str, card: dict, stub) -> dict:
    v = card.get("verdict") or {}
    prim = v.get("primary_path", "-")
    prereg, data = card.get("prereg") or {}, card.get("data") or {}
    tic = card.get("test_ic") or {}
    run = [("run id", card.get("run_id")), ("created (UTC)", card.get("created_utc")), ("symbol", card.get("symbol")),
           ("strategy name", card.get("strat_name")), ("git commit", card.get("git_commit")),
           ("dry run", card.get("dry_run")), ("runtime (s)", card.get("runtime_s")),
           ("pre-registration version", prereg.get("version")), ("pre-registration sha256", prereg.get("sha256")),
           ("lock sha256", prereg.get("lock_sha256")), ("lock ok", prereg.get("lock_ok"))]
    dwin = [("requested", " .. ".join(str(x) for x in data.get("requested") or []))]
    for seg, days in (data.get("segments") or {}).items():
        days = days or []
        dwin.append((seg, f"{days[0]} .. {days[-1]} ({len(days)} days)" if days else "-"))
    dwin += [(k, str(data.get(k))) for k in ("bars", "bars_with_price", "late_bars", "cfd_bars") if k in data]
    dwin += [("costs " + k, json.dumps(c, sort_keys=True)) for k, c in (data.get("costs") or {}).items()]
    top3 = []
    for p in card.get("top3") or []:
        top3.append(dict(rank=p.get("rank"), key=p.get("key"), name=p.get("name"), role=p.get("role"),
                         feature=p.get("feature"), horizon=p.get("horizon"),
                         disc=f"{num(p.get('disc_pic'), 4)} / {num(p.get('disc_t'), 1)}",
                         val=f"{num(p.get('val_pic'), 4)} / {num(p.get('val_t'), 1)}",
                         test=ic_t(tic.get(p.get("key")))))
    bt = []
    for path, segs in (card.get("backtest") or {}).items():
        rows = []
        for s in SEGMENTS + tuple(x for x in segs if x not in SEGMENTS):
            m = (segs or {}).get(s)
            if not isinstance(m, dict):
                continue
            b = m.get("boot") or {}
            ci = f"{num(b.get('net_bp_lo'))} .. {num(b.get('net_bp_p95'))}" if b else "-"
            rows.append((s, dict(trades=num(m.get("trades")), days=num(m.get("days")), gross=num(m.get("gross_bp")),
                                 cost=num(m.get("cost_bp")), net=num(m.get("net_bp")), ci=ci,
                                 hit=num(m.get("hit_rate"), 3), stops=num(m.get("stops_share"), 3),
                                 tpd=num(m.get("trades_per_day"), 1), total=num(m.get("total_net_bp"), 0),
                                 dd=num(m.get("max_drawdown_bp"), 0))))
        bt.append((path, rows))
    hyps = []
    for h in card.get("hypotheses") or []:
        b, va = h.get("best") or {}, h.get("validation") or {}
        hyps.append(dict(key=h.get("key"), name=h.get("name"), family=h.get("family"), tier=h.get("tier"),
                         status=h.get("status"), h=b.get("h", "-"), disc=ic_t(b), val=ic_t(va),
                         test=ic_t(tic.get(h.get("key"))), q=num(h.get("q"), 3),
                         passed=f"{h.get('pass_discovery', '-')} / {h.get('pass_validation', '-')}"))
    extra = {k: x for k, x in card.items() if k not in KNOWN}
    if card.get("selection_notes"):
        extra["selection_notes"] = card["selection_notes"]
    strat = card.get("strategy") or {}
    return dict(name=name, grade=verdict_label(v.get("grade", "-")), style=VERDICT_STYLE,
                deploy_status=DEPLOY_STATUS, deploy_purpose=DEPLOY_PURPOSE, deploy_style=DEPLOY_STYLE, primary_path=prim,
                reasons=v.get("reasons") or [], gaps=(card.get("deployability") or {}).get("bot_gaps") or [],
                run=run, data=dwin, top3=top3, params=_kv(strat), backtest=bt, hyps=hyps,
                extra=json.dumps(extra, indent=1, sort_keys=True) if extra else "", stub=stub)
