"""Ranked summary across tiers: primary tier (A-cfd if present, else A-proxy) with the other tier
as a robustness column. Writes ranked.csv / ranked.md next to the primary run.

    python research/binance_wide/rank.py research/output/binance_wide/cfd research/output/binance_wide/proxy
"""
import pathlib
import sys

import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance_wide"

from .registry import BY_KEY   # noqa: E402
from .report import table      # noqa: E402
from .seal import use_of       # noqa: E402


def main(primary, secondary=None, top=20):
    p = pathlib.Path(primary)
    H = pd.read_csv(p / "hypotheses.csv")
    H = H[H["cells"] > 0].copy()
    if secondary:
        S = pd.read_csv(pathlib.Path(secondary) / "hypotheses.csv")
        S = S[["hyp", "best_variant", "best_target", "best_t", "val_t", "candidate"]].rename(
            columns=lambda c: c if c == "hyp" else f"alt_{c}")
        H = H.merge(S, on="hyp", how="left")
    H["statement"] = H["hyp"].map(lambda k: BY_KEY[k].statement)
    H["use"] = [use_of(h, t) for h, t in zip(H["hyp"], H["best_target"])]
    H["rank_key"] = np.where(H["candidate"].fillna(False), 1, 0) * 1000 + H["val_t"].fillna(-99)
    H = H.sort_values("rank_key", ascending=False)
    H.to_csv(p / "ranked.csv", index=False)
    cols = ["hyp", "family", "best_variant", "best_target", "best_src", "best_stat", "best_t", "q_bh", "val_stat",
            "val_t", "val_p", "oos_ic", "oos_d_r2", "val_gross_bp", "val_net_bp", "candidate"]
    if secondary:
        cols += ["alt_best_variant", "alt_best_target", "alt_val_t", "alt_candidate"]
    cols = [c for c in cols if c in H]
    (p / "ranked.md").write_text(table(H.head(top), cols))
    return H


if __name__ == "__main__":
    main(*sys.argv[1:3])
