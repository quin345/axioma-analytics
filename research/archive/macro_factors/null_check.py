"""Null check for the v1 protocol (weekly-block IC). Recorded in FINDINGS_v1.md.

Runs the v1 block-IC statistic on the real decision table and on random-walk price paths with the same timestamps,
gaps and volatility. A valid test must not give a clear effect on the random-walk null.
python -m research.archive.macro_factors.null_check
"""
import json

import numpy as np
import pandas as pd
from scipy import stats

from .data import load_inputs
from .evaluate import block_ic, summarize
from .features import build
from .run import OUT

PAIRS = [("ret_120h", "fwd_ret_24h"), ("ret_24h", "fwd_ret_24h"), ("d1_mom5", "fwd_ret_24h")]


def random_walk_inputs(inp, rng):
    h = inp["H1"].copy()
    sd = np.log(h["close"]).diff().std()
    h["close"] = h["close"].iloc[0] * np.exp(np.cumsum(rng.normal(0, sd, len(h))))
    h["open"] = h["high"] = h["low"] = h["close"]
    out = dict(inp)
    out["H1"] = h
    return out


def main():
    inp = load_inputs()
    rng = np.random.default_rng(0)
    real = pd.read_parquet(OUT / "decision_table.parquet")
    result = {"real": {}, "random_walk": {}}
    for f, y in PAIRS:
        result["real"][f"{f}~{y}"] = summarize(block_ic(real, f, y))
    for k in range(5):
        d = build(random_walk_inputs(inp, rng))
        for f, y in PAIRS:
            result["random_walk"].setdefault(f"{f}~{y}", []).append(round(summarize(block_ic(d, f, y))["ic"], 3))
    # non-overlapping full-sample IC (one decision per 24 H1 bars), real data
    for f, y in PAIRS:
        x = real.iloc[::24][[f, y]].dropna()
        result["real"][f"{f}~{y}"]["full_sample_nonoverlap_ic"] = float(stats.spearmanr(x[f], x[y]).statistic)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "null_check_v1.json").write_text(json.dumps(result, indent=2, default=float))
    print(json.dumps(result, indent=2, default=float))


if __name__ == "__main__":
    main()
