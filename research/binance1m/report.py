"""research/output/binance1m/report.md and figures."""
import numpy as np
import pandas as pd

from .hypotheses import HYPOTHESES, PREREGISTERED_ON


def _fmt(x, nd=3):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return ""
    if isinstance(x, (bool, np.bool_)):
        return "yes" if x else "no"
    if isinstance(x, (int, np.integer)):
        return str(int(x))
    if isinstance(x, (float, np.floating)):
        return f"{x:.{nd}f}"
    return str(x)


def table(df, cols=None, nd=3):
    if df is None or len(df) == 0:
        return "(none)\n"
    cols = cols or list(df.columns)
    cols = [c for c in cols if c in df.columns]
    out = "| " + " | ".join(cols) + " |\n| " + " | ".join("---" for _ in cols) + " |\n"
    for _, r in df.iterrows():
        out += "| " + " | ".join(_fmt(r[c], nd) for c in cols) + " |\n"
    return out


def _plots(out, R):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return []
    files = []
    tr = R.get("b9_trades", {})
    if tr:
        fig, ax = plt.subplots(figsize=(9, 4.5))
        for k in ("base_rollover", "B9a_enter only if agree_rollover", "B9a_enter only if not agree_rollover"):
            t = tr.get(k)
            if t is not None and len(t):
                t = t.sort_values("entry_T")
                ax.plot(pd.to_datetime(t["entry_T"], unit="us"), t["pnl_bp"].cumsum(), label=k)
        ax.set_ylabel("cumulative bp (sum per trade)")
        ax.set_title("Holdout: 1-minute bot baseline vs B9a (tfi_vol_60s) filter")
        ax.legend(fontsize=8)
        fig.autofmt_xdate()
        fig.tight_layout()
        fig.savefig(out / "b9_equity.png", dpi=110)
        plt.close(fig)
        files.append("b9_equity.png")
    sc = R.get("screen")
    if sc is not None and len(sc):
        fig, ax = plt.subplots(figsize=(10, 5))
        for k, g in sc.groupby("h"):
            ax.scatter(np.arange(len(g)), g["pic_t"], label=f"h={k}", s=18)
        lab = sc[sc["h"] == sc["h"].min()]["factor"].tolist()
        ax.set_xticks(np.arange(len(lab)))
        ax.set_xticklabels(lab, rotation=70, fontsize=7)
        ax.axhline(0, color="k", lw=0.5)
        ax.axhline(2, color="r", lw=0.5, ls="--")
        ax.set_ylabel("discovery partial-IC t")
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(out / "screen_t.png", dpi=110)
        plt.close(fig)
        files.append("screen_t.png")
    return files


def write(out, res, F, R):
    L = []
    a = res["args"]
    L.append("# Binance XAUUSDT factors for the 1-minute XAUUSD CFD bot\n")
    L.append(f"Source `{a['source']}`, broker `{a['broker']}`, {a['start']}..{a['end']}. Pre-registered "
             f"{PREREGISTERED_ON} (research/binance1m/hypotheses.py). Availability lag {a['lag_ms']} ms "
             f"(sensitivity {a['lag_sens_ms']}), entry at slot_end + {a['entry_s']} s "
             f"(sensitivity {a['entry_sens_s']}).\n")
    L.append("## Pre-registered hypotheses\n")
    for h in HYPOTHESES:
        L.append(f"* **{h.key}** {h.statement} Variants: {', '.join(h.variants + h.live_variants)}"
                 f"{' (target: volatility)' if h.target == 'vol' else ''}.")
    L.append("")
    L.append("## Data\n")
    L.append(f"Valid bars {res.get('valid_bars')} over {res.get('valid_days')} days; joint session "
             f"{res['meta'].get('joint_hours', 0):.1f} h. Missing archives: {res['meta'].get('missing')}.\n")
    if "coverage" in R:
        c = R["coverage"].reset_index().rename(columns={"index": "day"})
        L.append(table(c))
    if "split" in res:
        L.append(f"Split: cut {res['split']['cut']}, discovery {res['split']['disc_bars']} valid bars, "
                 f"holdout {res['split']['hold_bars']}.\n")
    if res.get("meta", {}).get("funding"):
        L.append(f"Funding (REST, descriptive only): {res['meta']['funding']}\n")
    if res.get("status") == "insufficient data":
        L.append("**Too little data for the screen.** Frame written for inspection.\n")
        (out / "report.md").write_text("\n".join(L))
        return
    L.append("## Screen: per hypothesis, best variant on discovery, frozen and tested on holdout\n")
    L.append("pic = partial rank IC (controls: cfd_ret_1, cfd_ret_3, poc_dist_60, range_pos_12, events_z; "
             "B8 also realised_vol_pct), block = 1 h. q = BH over every variant x horizon. beta = bp per SD of "
             "the factor, Newey-West t. Walk-forward: expanding by day, OOS delta R^2 vs controls only.\n")
    L.append(table(R["picks"], ["hyp", "factor", "h", "disc_ic", "disc_pic", "disc_pic_t", "disc_q",
                                "disc_sign_consistent", "eligible", "hold_ic", "hold_pic", "hold_pic_t", "hold_pic_p",
                                "verdict", "disc_beta", "disc_beta_t", "hold_beta", "hold_beta_t", "oos_days",
                                "oos_d_r2", "oos_frac_better", "oos_ic"], nd=4))
    L.append("Full discovery table: `screen_discovery.csv`.\n")
    L.append("## Economics of each factor alone (holdout, |rolling z| > 1, hold h bars, taker at the touch)\n")
    L.append(table(R["econ"], ["hyp", "factor", "h", "trades", "hit", "gross_bp", "mean_bp", "t", "max_dd_bp"]))
    L.append("## B8 activity vs CFD volatility (holdout, partial IC given realised_vol_pct)\n")
    L.append(table(R["vol"]))
    L.append("## B9 filter on the live strategy (holdout)\n")
    L.append(f"Full-sample baseline (discovery + holdout, rollover): {res.get('baseline_full_sample')}\n")
    L.append(table(R["b9"], ["variant", "filter", "trades", "hit", "mean_bp", "t", "total_bp", "max_dd_bp",
                             "stop_share", "mean_bars", "gross_mid_bp", "welch_t_vs_disagree", "welch_p"]))
    L.append("gross_mid_bp = mid-to-mid P&L per trade (no spread); at icmarketssc's ~0.19 bp round-trip spread "
             "the net would be about gross_mid_bp - 0.19 (stop fills aside).\n")
    L.append("Entry-time and stop sensitivity (rollover):\n")
    L.append(table(R["b9_sens"], ["entry_s", "filter", "trades", "hit", "mean_bp", "t", "max_dd_bp", "stop_share",
                                  "gross_mid_bp"]))
    L.append("## B10 entry timing (holdout signal bars)\n")
    L.append("imp = gain in bp at traded prices from entering D s later; rule = delay when Binance moved against "
             "the trade side in the window.\n")
    L.append(table(R["b10"]))
    L.append("## Availability-lag sensitivity (holdout partial IC of the picks)\n")
    L.append(table(R["lag"]))
    if "b7_metrics_lag300_hold_y1" in res:
        L.append(f"B7 with metrics available 300 s after create_time (holdout, y_1): {res['b7_metrics_lag300_hold_y1']}\n")
    files = _plots(out, R)
    for f in files:
        L.append(f"![{f}]({f})\n")
    (out / "report.md").write_text("\n".join(L))
