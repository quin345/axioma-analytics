"""Execution scorecard and the timeframe verdict (docs/EXECUTION_PLAYBOOK.md section B).

summarize()  per group: trades, days, hit rate, mean / median net bp with t-CIs, per-day net bp, the mean
             decomposition, latencies, stop share.
verdict()    CONTINUE / DROP / NEED MORE DATA from the pre-declared rules in RULES.
weekly()     the one-screen text table per instance (CLI `scorecard`).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from scipy import stats

from .decompose import COMPONENTS, trade_frame

Z90 = 1.2816      # one-sided 90 %
Z80P = 0.8416     # power 80 %


STRATEGY_KEYS = ("entry_z", "stop_k", "grace_s", "data_grace_s", "exec", "exit_mode", "spread_guard_x_median",
                 "vol_shrink_z", "confirm_range", "rollover_same_side", "base_size_x_min", "limit_ttl_s",
                 "daily_loss_bps", "max_positions", "symbols")
SLOT_MIN = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60}


@dataclass(frozen=True)
class Rules:
    min_edge_bp: float = 2.0      # smallest net edge per trade worth running a 1m instance for; a timeframe of
    #                               T minutes needs min_edge_bp * sqrt(T) (per-trade edge and noise both grow ~sqrt(T))
    max_review_days: int = 60     # hard cap: still undecided -> DROP unless the mean reaches the minimum edge
    min_trades: int = 30          # no verdict before this many trades ...
    min_days: int = 5             # ... and this many distinct trading days
    max_days: int = 30            # calendar cap: by then a non-positive mean is a DROP
    sd_floor_bp: float = 10.0     # never plan with a smaller per-trade SD than this
    sd_prior_bp: float = 30.0     # SD used before an instance has min_trades


RULES = Rules()


def t_ci(x, level: float = 0.90) -> tuple[Optional[float], Optional[float]]:
    """Two-sided t interval of the mean at `level` (its bounds are one-sided (1+level)/2 bounds)."""
    x = pd.Series(x, dtype="float64").dropna()
    n = len(x)
    if n < 2:
        return None, None
    m, se = x.mean(), x.std(ddof=1) / math.sqrt(n)
    h = stats.t.ppf(0.5 + level / 2, n - 1) * se
    return m - h, m + h


def one_sided(x, z: float = Z90) -> tuple[Optional[float], Optional[float]]:
    """(lower, upper) one-sided bounds at the t quantile matching z (90 % by default)."""
    x = pd.Series(x, dtype="float64").dropna()
    n = len(x)
    if n < 2:
        return None, None
    q = stats.t.ppf(stats.norm.cdf(z), n - 1)
    m, se = x.mean(), x.std(ddof=1) / math.sqrt(n)
    return m - q * se, m + q * se


def min_edge(tf: str, rules: Rules = RULES) -> float:
    return rules.min_edge_bp * math.sqrt(SLOT_MIN.get(str(tf), 5))


def n_target(sd: float, rules: Rules = RULES, edge: Optional[float] = None) -> int:
    """Trades needed to see an `edge` bp/trade edge (default the 1m minimum) with 80 % power at one-sided 10 %."""
    sd = max(sd, rules.sd_floor_bp)
    return int(math.ceil(((Z90 + Z80P) * sd / (edge or rules.min_edge_bp)) ** 2))


def summarize(g: pd.DataFrame) -> dict:
    n = len(g)
    net = g["net_bp"].astype(float)
    days = g["day"].nunique()
    daily = g.groupby("day")["net_bp"].sum()
    lo90, hi90 = t_ci(net, 0.90)
    lo95, hi95 = t_ci(net, 0.95)
    lcb, ucb = one_sided(net)
    out = {
        "trades": n, "days": int(days), "trades_per_day": n / days if days else None,
        "hit": float((net > 0).mean()) if n else None,
        "mean_net_bp": float(net.mean()) if n else None, "median_net_bp": float(net.median()) if n else None,
        "sd_net_bp": float(net.std(ddof=1)) if n > 1 else None,
        "ci90": (lo90, hi90), "ci95": (lo95, hi95), "lcb90": lcb, "ucb90": ucb,
        "t": float(net.mean() / (net.std(ddof=1) / math.sqrt(n))) if n > 2 and net.std(ddof=1) > 0 else None,
        "net_bp_per_day": float(daily.mean()) if days else None, "ci90_per_day": t_ci(daily, 0.90),
        "sum_net_bp": float(net.sum()), "net_ccy": float(g["pnl_net"].sum()),
        "stop_share": float((g["reason"] == "stop").mean()) if n else None,
        "mean_hold_s": float(g["hold_s"].mean()) if n else None,
        "lat_decision_ms": _med(g, "lat_decision_ms"), "lat_entry_fill_ms": _med(g, "lat_entry_fill_ms"),
        "lat_exit_fill_ms": _med(g, "lat_exit_fill_ms"),
    }
    for c in COMPONENTS + ("price_bp",):
        out[f"m_{c}"] = float(g[c].mean()) if n else None
    return out


def _med(g, c):
    v = g[c].dropna()
    return float(v.median()) if len(v) else None


def verdict(s: dict, rules: Rules = RULES, pooled_sd: Optional[float] = None,
            best_other: Optional[pd.Series] = None, own: Optional[pd.Series] = None,
            tf: str = "5m") -> tuple[str, str, dict]:
    """(verdict, reason, plan) for one instance summary. best_other / own: daily net bp series (the
    relative rule compares per-day results, which is fair across timeframes)."""
    n, days = s["trades"], s["days"]
    sd = s["sd_net_bp"] if n >= rules.min_trades and s["sd_net_bp"] else (pooled_sd or rules.sd_prior_bp)
    edge = min_edge(tf, rules)
    need = max(n_target(sd, rules, edge), rules.min_trades)
    rate = s["trades_per_day"] or 0
    eta_days = None if rate <= 0 else max(math.ceil((need - n) / rate), rules.min_days - days, 0)
    plan = {"sd_used": sd, "min_edge_bp": edge, "n_target": need, "eta_trading_days": eta_days}
    if n < rules.min_trades or days < rules.min_days:
        return "NEED MORE DATA", (f"below the minimum sample ({n}/{rules.min_trades} trades, {days}/{rules.min_days} days)"), plan
    lcb, ucb = s["lcb90"], s["ucb90"]
    if ucb is not None and ucb < 0:
        return "DROP", f"net loss is clear: upper 90% bound {ucb:+.2f} bp/trade < 0", plan
    if lcb is not None and lcb > 0:
        return "CONTINUE", f"positive net edge: lower 90% bound {lcb:+.2f} bp/trade > 0", plan
    if n >= need and ucb is not None and ucb < edge:
        return "DROP", (f"{n} >= {need} trades and the upper 90% bound {ucb:+.2f} bp < the {edge:.1f} bp "
                        f"minimum edge for {tf}"), plan
    if best_other is not None and own is not None and n >= need and len(own) >= rules.min_days \
            and len(best_other) >= rules.min_days:
        d = own.mean() - best_other.mean()
        se = math.sqrt(own.var(ddof=1) / len(own) + best_other.var(ddof=1) / len(best_other))
        if d + Z90 * se < 0:
            return "DROP", f"worse than the best other instance by {d:+.1f} bp/day (upper 90% bound < 0)", plan
    if days >= rules.max_days and (s["mean_net_bp"] or 0) <= 0:
        return "DROP", f"{days} trading days without a positive mean", plan
    if days >= rules.max_review_days and (s["mean_net_bp"] or 0) < edge:
        return "DROP", f"{days} trading days, mean {s['mean_net_bp']:+.2f} bp below the {edge:.1f} bp minimum edge", plan
    return "NEED MORE DATA", (f"90% CI [{lcb:+.2f}, {ucb:+.2f}] bp spans 0 and the {edge:.1f} bp minimum edge; "
                              f"~{need} trades needed"), plan


def instance_table(tf: pd.DataFrame, rules: Rules = RULES) -> pd.DataFrame:
    """One row per instance: summary + verdict."""
    if tf.empty:
        return pd.DataFrame()
    pooled = tf["net_bp"].std(ddof=1) if len(tf) >= rules.min_trades else None
    rows = []
    sums = {i: summarize(g) for i, g in tf.groupby("instance")}
    daily = {i: g.groupby("day")["net_bp"].sum() for i, g in tf.groupby("instance")}
    for inst, s in sums.items():
        others = [daily[o] for o in sums if o != inst and sums[o]["trades"] >= rules.min_trades]
        best = max(others, key=lambda v: v.mean()) if others else None
        tfk = tf.loc[tf.instance == inst, "timeframe"].iloc[0]
        v, why, plan = verdict(s, rules, pooled, best, daily[inst], tfk)
        rows.append({"instance": inst, "timeframe": tfk, **s, "verdict": v, "why": why, **plan,
                     "config_changes": config_changes(tf, inst)})
    return pd.DataFrame(rows).sort_values("instance")


_RUN_CFG: dict = {}


def config_changes(tf: pd.DataFrame, inst: str) -> list:
    """Strategy settings that differ between the DEMO runs of an instance (a mixed sample)."""
    runs = set(tf.loc[tf.instance == inst, "run_id"].dropna().astype(int))
    cfgs = [c for (i, r), c in sorted(_RUN_CFG.items(), key=lambda kv: kv[0][1]) if i == inst and r in runs]
    out = []
    for k in STRATEGY_KEYS:
        vals = {json_key(c.get(k)) for c in cfgs}
        if len(vals) > 1:
            out.append(k)
    return out


def json_key(v):
    import json
    return json.dumps(v, sort_keys=True, default=str)


def integrity(data: dict) -> dict:
    """{instance: [problems]}: fills the order manager ignored (an untracked position: no time exit, no trade row,
    invisible to the daily-loss gate and the kill switch) and adopted trades (positions found at start-up)."""
    out: dict = {}
    tr = data.get("transitions", pd.DataFrame())
    if tr is not None and not tr.empty:
        bad = tr[tr["detail"].astype(str).str.contains("ignored ORDER_(?:PARTIAL_)?FILL", regex=True)]
        for inst, g in bad.groupby("instance"):
            out.setdefault(inst, []).append(f"{len(g)} fill(s) ignored by the order manager (untracked position): "
                                            + ", ".join(sorted(g["client_order_id"].astype(str))[:5]))
    t = data.get("trades", pd.DataFrame())
    if t is not None and not t.empty:
        ad = t[t["signal_id"].astype(str).eq("adopted")]
        for inst, g in ad.groupby("instance"):
            out.setdefault(inst, []).append(f"{len(g)} adopted trade(s) excluded from the stats "
                                            f"(net {g['pnl_net'].sum():+.2f} ccy)")
    return out


def _fmt(x, f="{:+.2f}"):
    return "  n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f.format(x)


def week_bounds(week: str) -> tuple[int, int]:
    """ISO week '2026-W46' (or '2026-46') -> (Monday 00:00 UTC, next Monday 00:00 UTC) in epoch ms."""
    import datetime as dt
    y, w = week.upper().replace("W", "").replace("-", " ").split()
    lo = dt.datetime.fromisocalendar(int(y), int(w), 1, ).replace(tzinfo=dt.timezone.utc)
    return int(lo.timestamp() * 1000), int((lo + dt.timedelta(days=7)).timestamp() * 1000)


def weekly(data: dict, quotes=None, days: Optional[int] = None, now_ms: Optional[int] = None,
           rules: Rules = RULES, week: Optional[str] = None) -> tuple[str, list]:
    """week: only trades that exited in that ISO week, and the header time is the end of the week (so two
    sources can be compared byte for byte)."""
    tf = trade_frame(data, quotes)
    from .decompose import run_configs
    _RUN_CFG.clear()
    _RUN_CFG.update(run_configs(data.get("runs", pd.DataFrame())))
    if week:
        wlo, whi = week_bounds(week)
        now_ms = whi
        if not tf.empty:
            tf = tf[(tf["exit_ms"] >= wlo) & (tf["exit_ms"] < whi)]
    now_ms = now_ms or int(time.time() * 1000)
    if days and not tf.empty:
        tf = tf[tf["exit_ms"] >= now_ms - days * 86_400_000]
    tab = instance_table(tf, rules)
    integ = integrity(data)
    L = [f"Execution scorecard  {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now_ms / 1000))} UTC  "
         f"(DEMO trades{'' if not days else f', last {days} days'}{'' if not week else f', ISO week {week}'}; bp of notional, after commission and swap)",
         f"Rules (docs/EXECUTION_PLAYBOOK.md B): no verdict before {rules.min_trades} trades and {rules.min_days} trading "
         f"days. CONTINUE if the lower 90% bound > 0. DROP if the upper 90% bound < 0; or after n_target trades it is "
         f"< the minimum edge ({rules.min_edge_bp:g} bp x sqrt(slot minutes)); or worse per day than the best other "
         f"instance; or {rules.max_days} days with mean <= 0; or {rules.max_review_days} days below the minimum edge.",
         "=" * 100]
    seen = set(tab["instance"]) if not tab.empty else set()
    insts = data.get("runs", pd.DataFrame())
    for inst in sorted(set(insts["instance"]) - seen if not insts.empty else []):
        L.append(f"{inst}   VERDICT: NEED MORE DATA  - no DEMO trades yet")
        for p in integ.get(inst, []):
            L.append(f"  ALERT: {p}")
    if tab.empty:
        return "\n".join(L), []
    for r in tab.to_dict("records"):
        L.append(f"{r['instance']} ({r['timeframe']})   VERDICT: {r['verdict']}  - {r['why']}")
        for p in integ.get(r["instance"], []):
            L.append(f"  ALERT: {p}")
        L.append(f"  trades {r['trades']}  days {r['days']}  per day {_fmt(r['trades_per_day'], '{:.1f}')}  "
                 f"hit {_fmt(100 * r['hit'], '{:.0f}')}%  stop share {_fmt(100 * r['stop_share'], '{:.0f}')}%  "
                 f"net ccy {_fmt(r['net_ccy'])}")
        L.append(f"  net bp/trade {_fmt(r['mean_net_bp'])} (median {_fmt(r['median_net_bp'])}, sd {_fmt(r['sd_net_bp'], '{:.1f}')}) "
                 f"90% CI [{_fmt(r['ci90'][0])}, {_fmt(r['ci90'][1])}]   net bp/day {_fmt(r['net_bp_per_day'])}")
        L.append(f"  where it goes (mean bp): edge {_fmt(r['m_signal_edge'])} | entry delay {_fmt(r['m_entry_delay'])} "
                 f"spread {_fmt(r['m_entry_spread'])} slip {_fmt(r['m_entry_slip'])} | exit delay {_fmt(r['m_exit_delay'])} "
                 f"spread {_fmt(r['m_exit_spread'])} slip {_fmt(r['m_exit_slip'])} | stops/forced {_fmt(r['m_early_exit'])} "
                 f"| commission {_fmt(r['m_commission'])} other {_fmt((r['m_feed_basis'] or 0) + (r['m_fx_rounding'] or 0) + (r['m_swap'] or 0))}")
        L.append(f"  latency (median ms): slot end->decision {_fmt(r['lat_decision_ms'], '{:.0f}')}  send->entry fill "
                 f"{_fmt(r['lat_entry_fill_ms'], '{:.0f}')}  exit send->fill {_fmt(r['lat_exit_fill_ms'], '{:.0f}')}")
        eta = r["eta_trading_days"]
        if r.get("config_changes"):
            L.append(f"  WARNING: strategy settings changed between runs ({', '.join(r['config_changes'])}): mixed sample")
        L.append(f"  sample plan: sd {r['sd_used']:.1f} bp, minimum edge {r['min_edge_bp']:.1f} bp -> n_target {r['n_target']} trades; "
                 f"{'first verdict in ~' + str(eta) + ' trading days at the current rate' if eta is not None else 'no trade rate yet'}")
        L.append("-" * 100)
    return "\n".join(L), tab.to_dict("records")
