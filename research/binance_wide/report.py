"""Markdown report for a tier run (research/output/binance_wide/<tier>/report.md)."""
import numpy as np
import pandas as pd

from .registry import BY_KEY, FAMILIES, PREREGISTERED_ON


def _fmt(x, d=3):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return ""
    if isinstance(x, (float, np.floating)):
        return f"{x:.{d}f}"
    return str(x)


def table(df, cols, d=3):
    if df is None or not len(df):
        return "(none)\n"
    head = "| " + " | ".join(cols) + " |\n| " + " | ".join("---" for _ in cols) + " |\n"
    body = "".join("| " + " | ".join(_fmt(r.get(c), d) for c in cols) + " |\n" for r in df.to_dict("records"))
    return head + body


def write(out, res, T, H, D7):
    L = [f"# Binance-wide hypotheses: tier `{res['tier']}`\n",
         f"Pre-registration {PREREGISTERED_ON} (research/binance_wide/registry.py). Target: {res['broker']}. "
         f"Window {res['window'][0]} .. {res['window'][1]}; panel rows {res['panel_rows']} on {res['days']} days; "
         f"closures {res['closures']}; funding events {res['funding_events']}.\n"]
    if res["tier"] == "explore":
        L.append("**Exploratory tier: this window was screened twice before. Nothing here is evidence.**\n")
    if "split" in res:
        L.append(f"Split: discovery {res['split']['discovery']} ({res['split']['disc_rows']} rows, closures "
                 f"{res['split']['disc_closures']}), validation {res['split']['validation']} ({res['split']['val_rows']} rows, "
                 f"closures {res['split']['val_closures']}).\n")
    L.append(f"Cells scored: {res['n_cells']} over {res['n_hypotheses_scored']} hypotheses; "
             f"features {res['n_features']}, Li-Ji effective number of features {res['meff_features']:.1f}.\n")
    if "fidelity" in res:
        L.append(f"Index-vs-CFD fidelity (1-minute returns): {res['fidelity']}\n")
    Hs = H.copy()
    Hs["statement"] = Hs["hyp"].map(lambda k: BY_KEY[k].statement if k in BY_KEY else "")
    Hs = Hs.sort_values(["candidate", "val_t"] if "candidate" in Hs else ["p_simes"],
                        ascending=[False, False] if "candidate" in Hs else [True])
    cols = ["hyp", "family", "cells", "p_simes", "q_bh", "best_variant", "best_target", "best_src", "best_stat",
            "best_t", "frozen_sign"]
    if "val_t" in Hs:
        cols += ["val_stat", "val_t", "val_p", "oos_ic", "oos_d_r2", "val_gross_bp"] + \
            (["val_net_bp"] if "val_net_bp" in Hs else []) + ["candidate"]
    L.append("## Hypotheses (Simes over cells, BH across hypotheses; best discovery cell frozen)\n")
    L.append(table(Hs, cols))
    L.append("\n## Families\n")
    fam = H.groupby("family").agg(hyps=("hyp", "size"), disc_pass=("disc_pass", "sum"))
    if "candidate" in H:
        fam["candidates"] = H.groupby("family")["candidate"].sum()
    fam.index = [f"{k} {FAMILIES.get(k, '')}" for k in fam.index]
    L.append(table(fam.reset_index().rename(columns={"index": "family"}), list(fam.reset_index().rename(columns={"index": "family"}).columns)))
    L.append("\n## Top 30 cells by t (discovery / exploratory slice)\n")
    L.append(table(T.sort_values("t", ascending=False).head(30),
                   ["hyp", "variant", "target", "src", "n", "stat", "t", "p", "q_flat", "raw", "raw_t"]))
    if D7 is not None and len(D7):
        L.append("\n## Closures (F7)\n")
        L.append(table(D7.groupby("type").agg(n=("gap", "size"), mean_abs_gap=("absgap", "mean"),
                                              mean_bn_abs=("cl_bn_ret", lambda s: s.abs().mean()),
                                              corr_gap_bn=("gap", lambda s: s.corr(D7.loc[s.index, "cl_bn_ret"]))).reset_index(),
                       ["type", "n", "mean_abs_gap", "mean_bn_abs", "corr_gap_bn"]))
    if res.get("overlays"):
        L.append("\n## F10 bot overlays (bot simulator; bp per trade at traded prices)\n")
        L.append(table(pd.DataFrame(res["overlays"]), ["test", "n_base", "base_bp", "n_agree", "agree_bp", "n_disagree",
                                                        "disagree_bp", "n_kept", "kept_bp", "n_removed", "removed_bp",
                                                        "welch_t", "p_one_sided", "filtered_n", "filtered_bp", "delta_bp"], 2))
    if "stale1" in res and res["stale1"]:
        L.append("\n## Stale-by-one-bucket robustness (validation)\n")
        L.append(table(pd.DataFrame(res["stale1"]), ["hyp", "val_stat_stale1", "val_t_stale1"]))
    (out / "report.md").write_text("\n".join(L))
