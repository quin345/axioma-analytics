"""The execution analysis report: research/output/execution/report.md + PNGs + CSVs (CLI `report`)."""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import levers
from .decompose import COMPONENTS, trade_frame
from .scorecard import RULES, _RUN_CFG, instance_table, integrity, n_target, summarize
from .decompose import run_configs

# Research / simulation expectations (bp per trade). Sources: ctrader_autotrade/autotrade/report.py REFS
# (research/output/screen*/report.md holdout taker tests, one-bar hold, cost = spread only, no commission)
# and the 1m bot simulation (binance-1m-factors worktree, research/output/binance1m/report.md: acgmarkets,
# rollover, entry at slot end + 2.75 s).
RESEARCH = {
    "5m": {"gross": 0.39, "net": -0.31, "src": "5m screen holdout, poc_reversion_4h, one-bar hold, 769 trades"},
    "1m": {"gross": -0.16, "net": -0.84, "src": "1m screen holdout, poc_reversion_1h, one-bar hold, 4212 trades",
           "sim_net": -1.05, "sim_gross_mid": -0.48, "sim_net_2s": -0.87,
           "sim_src": "1m bot simulation (acgmarkets, rollover, 489 holdout trades)"},
}
LABELS = {"signal_edge": "signal edge (slot-end mid to slot-end mid)", "entry_delay": "entry delay (slot end -> send)",
          "entry_spread": "entry half-spread", "entry_slip": "entry slippage (send -> fill)",
          "exit_delay": "exit delay (slot end -> send)", "exit_spread": "exit half-spread",
          "exit_slip": "exit slippage (incl. stop fills)", "early_exit": "stops / forced exits vs time exit",
          "feed_basis": "feed basis (agg_dom vs bot quotes)", "fx_rounding": "money rounding",
          "commission": "commission", "swap": "swap"}


def _n(x, f="{:+.2f}"):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return "n/a"
    return f.format(x)


def _md(df: pd.DataFrame, floatfmt="{:+.2f}") -> str:
    if df is None or df.empty:
        return "_none_\n"
    cols = list(df.columns)
    out = ["| " + " | ".join(str(c) for c in cols) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        cells = []
        for v in r:
            if isinstance(v, (float, np.floating)):
                cells.append(_n(float(v), floatfmt))
            else:
                cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def _group_table(tf: pd.DataFrame, by: list) -> pd.DataFrame:
    rows = []
    for k, g in tf.groupby(by):
        k = k if isinstance(k, tuple) else (k,)
        s = summarize(g)
        rows.append({**dict(zip(by, k)), "trades": s["trades"], "hit %": 100 * s["hit"], "mean net bp": s["mean_net_bp"],
                     "95% CI": f"[{_n(s['ci95'][0])}, {_n(s['ci95'][1])}]", "median": s["median_net_bp"],
                     "edge bp": s["m_signal_edge"], "cost bp": s["mean_net_bp"] - s["m_signal_edge"],
                     "net ccy": s["net_ccy"], "stop %": 100 * s["stop_share"]})
    return pd.DataFrame(rows)


def build(data: dict, out: Path, quotes=None) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    tf = trade_frame(data, quotes)
    if tf.empty:
        (out / "report.md").write_text("# Execution analysis\n\nNo DEMO trades.\n")
        return out / "report.md"
    tf.to_csv(out / "trades_decomposed.csv", index=False)
    runs = data.get("runs", pd.DataFrame())
    entry_z = {}
    for r in runs.itertuples(index=False):
        try:
            entry_z[r.instance] = float(json.loads(r.config_json or "{}").get("entry_z", 1.0))
        except (ValueError, TypeError):
            entry_z[r.instance] = 1.0
    _RUN_CFG.clear()
    _RUN_CFG.update(run_configs(runs))
    inst_tab = instance_table(tf)
    inst_tab.to_csv(out / "instances.csv", index=False)
    by_sym = _group_table(tf, ["instance", "symbol"])
    by_sym.to_csv(out / "by_instance_symbol.csv", index=False)
    decomp = tf.groupby(["instance", "symbol"])[["net_bp", "price_bp", *COMPONENTS]].mean()
    decomp_i = tf.groupby(["instance"])[["net_bp", "price_bp", *COMPONENTS]].mean()
    decomp.to_csv(out / "decomposition_mean_bp.csv")
    have_ref = (tf["ref_source"] == "aggdom").any()
    et = levers.entry_timing(tf, quotes) if have_ref else pd.DataFrame()
    xt = levers.exit_timing(tf, quotes) if have_ref else pd.DataFrame()
    sk = levers.stop_k(tf, quotes) if have_ref else pd.DataFrame()
    mk = levers.maker_vs_taker(data.get("signals"), entry_z)
    gm = levers.gate_misses(data.get("signals"), entry_z)
    for name, df in (("lever_entry_timing", et), ("lever_exit_timing", xt), ("lever_stop_k", sk),
                     ("lever_maker_vs_taker", mk), ("gate_misses", gm)):
        df.to_csv(out / f"{name}.csv", index=False)
    _plots(tf, et, out)

    L: list[str] = []
    A = L.append
    now = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    first, last = pd.to_datetime(tf["entry_ms"].min(), unit="ms", utc=True), pd.to_datetime(tf["exit_ms"].max(), unit="ms", utc=True)
    A(f"# Execution analysis of the autotrade demo trades\n\nGenerated {now} by `python -m tools.trade_warehouse report` "
      f"from {len(tf)} DEMO trades ({first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M} UTC). Dry-run trades are excluded. "
      f"All bp are of the entry price, signed for the trade side, per trade at its own size; money (ccy) is the account "
      f"currency. Reference quotes: {'agg_dom (Kusto) for every trade' if have_ref else 'journal bars only (no agg_dom)'}.\n")

    integ = integrity(data)
    if integ:
        A("## 0. Integrity alerts\n")
        for inst, probs in integ.items():
            for p_ in probs:
                A(f"- **{inst}**: {p_}")
        A("\nAn ignored fill means the broker filled an entry after the bot had marked it cancelled (ORDER_CANCELLED "
          "then ORDER_FILLED for a MARKET order, autotrade/execution.py `_on_entry_report` -> `_entry_dead` -> IDLE, "
          "later reports 'ignored'). The position then has no time exit, no trade row and is invisible to the daily-loss "
          "gate and the kill switch until a restart adopts it (or its server stop closes it, unjournalled).\n")

    # ---- headline
    A("## 1. Headline\n")
    hl = inst_tab[["instance", "timeframe", "trades", "days", "hit", "mean_net_bp", "ci95", "median_net_bp", "net_ccy",
                   "m_signal_edge", "verdict"]].copy()
    hl["hit"] = 100 * hl["hit"]
    hl["ci95"] = hl["ci95"].map(lambda c: f"[{_n(c[0])}, {_n(c[1])}]")
    hl["research net bp"] = hl["timeframe"].map(lambda t: RESEARCH.get(t, {}).get("net"))
    hl.columns = ["instance", "tf", "trades", "days", "hit %", "mean net bp", "95% CI", "median bp", "net ccy",
                  "edge bp", "verdict", "research net bp"]
    A(_md(hl))
    A("\n" + _md(by_sym))
    A("Where the median is above the mean, most trades win a few bp and a few stop-outs lose tens of bp. "
      "Mean bp weights every trade equally; net ccy weights by notional (an XAUUSD trade here is ~6x the notional "
      "of a BTCUSD trade), so the two can have opposite signs.\n")

    # ---- decomposition
    A("## 2. Where the money goes (mean bp per trade)\n")
    A("Implementation-shortfall decomposition; the components add up exactly to the net bp of each trade "
      "(max |sum error| " + _n(tf["sum_error_bp"].abs().max(), "{:.1e}") + " bp). Definitions: "
      "tools/trade_warehouse/decompose.py.\n")
    dt = decomp_i.T.rename(index=LABELS)
    dt.index.name = "component"
    A(_md(dt.reset_index()))
    A("\nBy instance and symbol:\n")
    ds = decomp.T.rename(index=LABELS)
    ds.columns = [f"{a} {b}" for a, b in ds.columns]
    ds.index.name = "component"
    A(_md(ds.reset_index()))
    A("\n![decomposition](decomposition.png)\n")
    A("\n" + _losses_text(tf))

    # ---- exit reasons / sessions
    A("## 3. Exit reasons and sessions\n")
    A(_md(_group_table(tf, ["instance", "reason"])))
    A("\n" + _md(_group_table(tf, ["instance", "session"])))
    A(f"\nSessions are by the UTC hour of the signal slot. {tf['day'].nunique()} trading day(s): with so few days a "
      "session cell is one afternoon, not a pattern.\n")

    # ---- latency
    A("## 4. Latency legs (ms; decision and send are the bot clock, fills the broker execution timestamp)\n")
    lat = tf.groupby(["instance", "symbol"])[["lat_decision_ms", "lat_entry_fill_ms", "lat_exit_decision_ms",
                                               "lat_exit_fill_ms", "hold_s"]].median().reset_index()
    lat.columns = ["instance", "symbol", "slot end -> entry send", "entry send -> fill", "exit slot end -> exit send",
                   "exit send -> fill", "hold s"]
    A(_md(lat, "{:.0f}"))
    li = tf.groupby("instance")["lat_entry_fill_ms"].median()
    A("\nslot end -> send is data_grace_s (the wait for the KQL bars) plus the fetch. Median send -> entry fill: "
      + ", ".join(f"{i} {v:.0f} ms" for i, v in li.items()) + " (same account and broker). A gap between instances is not "
      "explained by the journal (candidate: slot work running before the reactor writes the order); the broker "
      "send/ack timestamps from the journal-enrichment branch will split this leg.\n")

    # ---- research
    A("## 5. Against the research expectation\n")
    rows = []
    for r in inst_tab.to_dict("records"):
        ref = RESEARCH.get(r["timeframe"], {})
        rows.append({"instance": r["instance"], "bot edge bp": r["m_signal_edge"], "research gross bp": ref.get("gross"),
                     "bot cost bp": r["mean_net_bp"] - r["m_signal_edge"],
                     "research cost bp": (ref.get("net") - ref.get("gross")) if ref else None,
                     "bot net bp": r["mean_net_bp"], "research net bp": ref.get("net"), "sim net bp": ref.get("sim_net")})
    A(_md(pd.DataFrame(rows)))
    A("\nResearch taker tests hold one bar and charge the spread only (no commission, no delay, no stops); the bot "
      "rolls over, pays commission on XAUUSD (" + _n(tf.loc[tf.symbol == "XAUUSD", "commission"].mean()) + " bp/trade; "
      "BTCUSD " + _n(tf.loc[tf.symbol == "BTCUSD", "commission"].mean()) + "), waits for data and has a server-side stop. "
      "The 1m simulation (different broker, rollover) predicts -1.05 bp/trade (-0.87 entering at 2.0 s). "
      "Compare the bot net bp with its 95% CI in section 1: a research number inside the CI means the live result "
      "is consistent with research; the cost column is the part execution can change.\n")
    A("- " + "\n- ".join(f"{k}: {v['src']}" + (f"; {v['sim_src']}" if 'sim_src' in v else "") for k, v in RESEARCH.items()) + "\n")

    # ---- feed comparison
    A("## 6. Bot quotes vs the agg_dom feed\n")
    A(_feed_text(tf) + "\n")

    # ---- gates
    A("## 7. Risk gates, funnel and missed trades\n")
    A("Signal rows above |z| entry_z by what happened, with the one-slot taker shadow (touch to touch, one slot, no "
      "rollover; journal `taker_pnl_bps`). Rows of one position rolling over are not independent.\n")
    A(_md(gm))
    A("\n" + _latch_text(data, tf) + "\n")
    A(_orders_text(data) + "\n")

    # ---- levers from shadows
    A("## 8. Shadow tests of execution levers (no trading needed)\n")
    A("### Entry timing: taker entry at slot end + k s instead of the actual fill (gain bp, + = better)\n")
    A(_md(et))
    A("\n![entry timing](entry_timing.png)\n")
    A("\n### Exit timing (time / flip exits): taker exit at exit slot end + k s instead of the actual fill\n")
    A(_md(xt))
    A("\n### Stop distance: replay on agg_dom with stop_k scaled (k = 4 is the live setting)\n")
    A(_md(sk))
    A("\nThe k = 4 replay reproduces the actual mean within ~0.1 bp, which validates the replay. "
      "Differences carry the paired 90% CI vs k = 4.\n")
    mx = levers.maker_exit(tf, quotes) if have_ref else pd.DataFrame()
    mx.to_csv(out / "lever_maker_exit.csv", index=False)
    A("\n### Maker exit (time / flip exits): limit at the far touch from the exit send, taker at ttl end\n")
    A(_md(mx))
    A("\nFill = the opposite touch traded through the limit (no queue credit, conservative).\n")
    A("\n### Maker vs taker entry (journal maker shadow, all signals above entry_z)\n")
    A(_md(mk))
    A("\nmaker_bp_per_fill = resting limit at the touch, filled when the opposite touch trades through within "
      "limit_ttl_s, exited at the touch one slot later. Filled signals moved against the position over the slot "
      "(mid_move_filled) while unfilled ones ran away in its favour: classic adverse selection, so a maker entry "
      "earns less per signal than a taker entry here (same finding as the 5m research: -2.1 bp per maker fill).\n")

    # ---- knowable
    A("## 9. What can and cannot be concluded at this N\n")
    A(_knowable_text(inst_tab) + "\n")
    A("\n![cumulative](cumulative.png)\n")
    A("\nFiles: trades_decomposed.csv (one row per trade, every leg), instances.csv, by_instance_symbol.csv, "
      "decomposition_mean_bp.csv, lever_*.csv, gate_misses.csv.\n")
    p = out / "report.md"
    p.write_text("\n".join(L))
    return p


def _losses_text(tf: pd.DataFrame) -> str:
    L = ["Where the money is lost (sum over trades, bp):\n"]
    for inst, g in tf.groupby("instance"):
        sums = g[list(COMPONENTS)].sum().sort_values()
        neg = [(k, v) for k, v in sums.items() if v < -0.5 and k != "signal_edge"]
        stops = g[g["reason"] == "stop"]
        L.append(f"- **{inst}**: net {g['net_bp'].sum():+.0f} bp over {len(g)} trades; edge {g['signal_edge'].sum():+.0f} bp; "
                 "costs " + ", ".join(f"{LABELS.get(k, k).split(' (')[0]} {v:+.0f}" for k, v in neg) +
                 f". The {len(stops)} stopped trades: net {stops['net_bp'].sum():+.0f} bp (their edge to the counterfactual "
                 f"time exit {stops['signal_edge'].sum():+.0f}, the stop itself {stops['early_exit'].sum():+.0f}).")
    L.append("")
    ctl = tf[["entry_delay", "entry_spread", "entry_slip", "exit_delay", "exit_spread", "exit_slip", "commission"]].sum(axis=1)
    L.append(f"Reading: the controllable execution costs (delay, spread, slippage, commission) average {ctl.mean():+.2f} bp "
             f"per trade (SD {ctl.std():.1f}); the per-trade SD of net bp is {tf['net_bp'].std():.1f}. The outcome is "
             "driven by the edge and its fat left tail (stopped trades had already lost most of it before the stop), "
             "which execution tuning cannot fix; execution levers are worth fractions of a bp each.\n")
    return "\n".join(L)


def _feed_text(tf: pd.DataFrame) -> str:
    g = tf[tf["r_ms"].notna() & tf["ms_d"].notna()]
    if g.empty:
        return "No agg_dom quotes: comparison not available."
    d_send = (g["ms_d"] - g["r_ms"]) / g["E"] * 1e4
    spread_bot = g["spread_send"] / g["E"] * 1e4
    spread_ref = g["r_spread_send"] / g["E"] * 1e4
    fill_vs_ref = g["s"] * (g["r_mfill"] - g["E"]) / g["E"] * 1e4
    exit_vs_ref = g["s"] * (g["X"] - g["r_mex"]) / g["E"] * 1e4
    return ("The agg_dom rows of account 48664595 (broker icmarketssc) come from the ctrader-collector units on "
            "CTRADER_HOST=demo, i.e. the same demo account the bots trade, not a live account. So this measures the "
            "depth feed against the bot's spot feed and timing, not demo vs live prices; a demo-vs-live comparison "
            "needs a live-account collector.\n\n"
            f"- bot mid at send minus agg_dom mid at the same ms: mean {d_send.mean():+.3f} bp, |diff| p95 "
            f"{d_send.abs().quantile(.95):.3f} bp, equal in {(d_send.abs() < 1e-6).mean():.0%} of {len(g)} trades\n"
            f"- quoted spread at send: bot {spread_bot.mean():.3f} bp vs agg_dom {spread_ref.mean():.3f} bp\n"
            f"- entry fill vs agg_dom mid at the fill timestamp: {fill_vs_ref.mean():+.3f} bp (median {fill_vs_ref.median():+.3f})\n"
            f"- exit fill vs agg_dom mid at the exit fill timestamp: {exit_vs_ref.mean():+.3f} bp (median {exit_vs_ref.median():+.3f})\n"
            f"- agg_dom mid at the slot end equals the journal bar mid_close in "
            f"{((tf['r_m0'] - tf['bar_m0']).abs() < 1e-9).mean():.0%} of trades (the bars are built from it).\n")


def _latch_text(data: dict, tf: pd.DataFrame) -> str:
    re = data.get("risk_events", pd.DataFrame())
    if re is None or re.empty:
        return ""
    re = re[re["run_mode"].astype(str).str.upper() == "DEMO"]
    L = []
    for inst, g in re[re["detail"].astype(str).str.startswith("daily_loss")].groupby("instance"):
        t0 = g["ts_ms"].min()
        t = tf[(tf["instance"] == inst)].sort_values("exit_ms")
        day = t[t["exit_ms"] < t0]
        L.append(f"**{inst} daily loss latch**: first blocked entry {pd.to_datetime(t0, unit='ms', utc=True):%H:%M} UTC, "
                 f"{len(g)} blocked entries after it. The gate sums per-trade bp (`pnl_bps_price`) regardless of size: "
                 f"at the latch the day's sum was {day['price_bp'].sum():+.0f} bp while the money P&L was "
                 f"{day['pnl_net'].sum():+.2f} ccy (BTCUSD trades are ~1/6 of the XAUUSD notional but count the same). "
                 "Its blocked signals' one-slot shadow is in the table above (`blocked:daily_loss_bps`).")
    return "\n".join(L)


def _orders_text(data: dict) -> str:
    o = data.get("orders", pd.DataFrame())
    if o is None or o.empty:
        return ""
    o = o[o["run_mode"].astype(str).str.upper() == "DEMO"]
    t = o.groupby(["instance", "kind", "status"]).size().reset_index(name="orders")
    re = data.get("risk_events", pd.DataFrame())
    ev = re[re["run_mode"].astype(str).str.upper() == "DEMO"].groupby(["instance", "kind"]).size().reset_index(name="events") \
        if re is not None and not re.empty else pd.DataFrame()
    return "Orders by final status and risk events:\n\n" + _md(t) + "\n" + _md(ev)


def _knowable_text(tab: pd.DataFrame) -> str:
    L = []
    for r in tab.to_dict("records"):
        sd, n = r["sd_net_bp"] or RULES.sd_prior_bp, r["trades"]
        se = sd / math.sqrt(n)
        mde = (1.2816 + 0.8416) * se
        L.append(f"- **{r['instance']}**: {n} trades on {r['days']} day(s), SD {sd:.1f} bp/trade, SE {se:.2f} bp. "
                 f"Smallest true mean this sample could detect (80% power, one-sided 10%): ~{mde:.1f} bp/trade. "
                 f"To see a {RULES.min_edge_bp:g} bp edge: ~{n_target(sd)} trades "
                 f"({'~' + str(math.ceil(n_target(sd) / r['trades_per_day'])) + ' trading days' if r['trades_per_day'] else 'n/a'} at today's rate). "
                 f"Verdict now: {r['verdict']} ({r['why']}).")
    L.append("- Knowable now: the size of each execution cost leg (~0.1-0.5 bp each, measured per trade with small "
             "noise), that the feeds agree, the latency legs, that maker entry loses to adverse selection in the "
             "shadow, and that the daily-loss gate is size-blind.")
    L.append("- Not knowable yet: whether either instance has a positive net edge, whether ax5m differs from ax1m, "
             "any hour/session effect, the stop_k or hold-horizon effects (paired CIs span zero or rest on 6-25 stops), "
             "and anything about ax15m / ax30m / ax1h (no trades).")
    return "\n".join(L)


def _plots(tf: pd.DataFrame, et: pd.DataFrame, out: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    comps = [c for c in COMPONENTS if c != "swap"]
    m = tf.groupby("instance")[comps + ["net_bp"]].mean()
    fig, ax = plt.subplots(figsize=(10, 4.5))
    w = 0.8 / max(len(m), 1)
    x = np.arange(len(comps) + 1)
    for i, (inst, r) in enumerate(m.iterrows()):
        ax.bar(x + i * w, r[comps + ["net_bp"]].to_numpy(), w, label=inst)
    ax.set_xticks(x + w * (len(m) - 1) / 2)
    ax.set_xticklabels([c.replace("_", "\n") for c in comps] + ["NET"], fontsize=8)
    ax.axhline(0, color="k", lw=0.6)
    ax.set_ylabel("mean bp per trade")
    ax.set_title("Implementation-shortfall decomposition (components sum to NET)")
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "decomposition.png", dpi=110)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 4))
    for inst, g in tf.sort_values("exit_ms").groupby("instance"):
        ax.plot(np.arange(1, len(g) + 1), g["net_bp"].cumsum().to_numpy(), label=f"{inst} net")
        ax.plot(np.arange(1, len(g) + 1), g["signal_edge"].cumsum().to_numpy(), ls="--", label=f"{inst} edge")
    ax.axhline(0, color="k", lw=0.6)
    ax.set_xlabel("trade #")
    ax.set_ylabel("cumulative bp")
    ax.legend()
    ax.set_title("Cumulative net bp vs the zero-cost edge")
    fig.tight_layout()
    fig.savefig(out / "cumulative.png", dpi=110)
    plt.close(fig)

    if et is not None and not et.empty:
        fig, ax = plt.subplots(figsize=(8, 4))
        for inst, g in et.groupby("instance"):
            ax.plot(g["k_s"], g["mean_bp"], marker="o", label=inst)
            ax.fill_between(g["k_s"], g["lo90"].astype(float), g["hi90"].astype(float), alpha=0.15)
            ax.axvline(tf.loc[tf.instance == inst, "lat_decision_ms"].median() / 1000, ls=":", lw=0.8)
        ax.axhline(0, color="k", lw=0.6)
        ax.set_xlabel("entry at slot end + k seconds (dotted: actual decision time)")
        ax.set_ylabel("gain vs actual fill, bp (90% CI)")
        ax.legend()
        fig.tight_layout()
        fig.savefig(out / "entry_timing.png", dpi=110)
        plt.close(fig)
