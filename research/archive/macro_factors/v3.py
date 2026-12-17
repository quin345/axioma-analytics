"""PREREGISTRATION_v3.md: v2 statistics with family-wise calibration of the selection threshold.

python -m research.archive.macro_factors.v3    (calibration 100 paths, gate 20 paths, then the real run; ~tens of minutes)
"""
import json
import time

import numpy as np
import pandas as pd

from .data import load_inputs
from .evaluate import bh_adjust, bonferroni_z  # noqa: F401  (bonferroni kept for the record)
from .features import FEATURES, TARGETS, build
from .run import OUT
from .v2 import (ALPHA, B, EMBARGO_POINTS, MIN_SHIFT, _complete, _rank_corr, random_walk_points, sample_points,
                 shift_p)

C_PATHS = 100
G_PATHS = 20
CAL_PCTL = 5
GATE_MAX_HITS = 3
TRAIN_CAL_SEED = 1000
GATE_SEED = 5000


def split(points):
    cut = points["t"].quantile(0.6)
    train = points[points["t"] < cut]
    hold = points[points["t"] >= cut].iloc[EMBARGO_POINTS:]
    return train, hold, cut


def train_pvalues(train, rng):
    rows = []
    for f in FEATURES:
        for y in TARGETS:
            xt, yt = _complete(train, f, y)
            ic = _rank_corr(xt, yt)
            p = shift_p(xt, yt, ic, rng)
            rows.append({"feature": f, "target": y, "train_n": len(xt), "train_ic": ic, "train_p": p})
    return pd.DataFrame(rows)


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    inp = load_inputs()

    # 1. calibration: min train p over the family, on random paths
    mins = []
    for i in range(C_PATHS):
        rng = np.random.default_rng(TRAIN_CAL_SEED + i)
        pts = random_walk_points(inp, rng)
        train, _, _ = split(pts)
        mins.append(float(np.nanmin(train_pvalues(train, rng)["train_p"].values)))
        print(f"calibration {i + 1}/{C_PATHS} min_p={mins[-1]:.4f} ({time.time() - t0:.0f}s)", flush=True)
    c = float(np.nanpercentile(mins, CAL_PCTL))
    print(f"critical value c (5th pct of min p over {C_PATHS} paths) = {c:.5f}", flush=True)

    # 2. gate: fresh random paths, count paths with any selection
    hits = []
    for i in range(G_PATHS):
        rng = np.random.default_rng(GATE_SEED + i)
        pts = random_walk_points(inp, rng)
        train, _, _ = split(pts)
        n_sel = int((train_pvalues(train, rng)["train_p"] <= c).sum())
        hits.append(n_sel)
        print(f"gate {i + 1}/{G_PATHS} selected={n_sel} ({time.time() - t0:.0f}s)", flush=True)
    paths_with_hit = int(sum(h > 0 for h in hits))
    gate_passed = paths_with_hit <= GATE_MAX_HITS
    gate = {"paths": G_PATHS, "paths_with_selection": paths_with_hit, "selections_per_path": hits,
            "max_allowed_paths": GATE_MAX_HITS, "passed": bool(gate_passed)}
    print("gate:", json.dumps(gate), flush=True)
    cal = {"calibration_paths": C_PATHS, "min_p_quantiles": {str(q): float(np.nanpercentile(mins, q))
                                                              for q in (1, 5, 25, 50)}, "critical_c": c}
    (OUT / "v3_calibration.json").write_text(json.dumps({"calibration": cal, "gate": gate}, indent=2))
    if not gate_passed:
        print("GATE FAILED: real run not executed (see PREREGISTRATION_v3.md).", flush=True)
        return 2

    # 3. real run
    inp_points = sample_points(build(inp))
    rng = np.random.default_rng(SEED_REAL := 42)
    train, hold, cut = split(inp_points)
    res = train_pvalues(train, rng)
    res["selected"] = (res["train_p"] <= c) & res["train_ic"].notna()
    k = int(res["selected"].sum())
    alpha_k = ALPHA / k if k else np.nan
    res["hold_n"] = 0
    res["hold_ic"] = np.nan
    res["hold_p"] = np.nan
    res["confirmed"] = False
    for i, r in res[res["selected"]].iterrows():
        xh, yh = _complete(hold, r["feature"], r["target"])
        ic_h = _rank_corr(xh, yh)
        p_h = shift_p(xh, yh, ic_h, rng)
        res.loc[i, ["hold_n", "hold_ic", "hold_p"]] = [len(xh), ic_h, p_h]
        res.loc[i, "confirmed"] = bool(np.sign(ic_h) == np.sign(r["train_ic"]) and np.isfinite(p_h)
                                       and p_h < alpha_k)
    res.to_csv(OUT / "v3_all_tests.csv", index=False)
    summary = {"points": int(len(inp_points)), "train_points": int(len(train)), "holdout_points": int(len(hold)),
               "cut": str(cut), "critical_c": c, "selected": k, "confirmed": int(res["confirmed"].sum()),
               "gate": gate, "shifts": B, "seed": SEED_REAL}
    (OUT / "v3_results.json").write_text(json.dumps(summary, indent=2, default=float))
    print(json.dumps(summary, indent=2, default=float), flush=True)
    print(res.sort_values("train_p")[["feature", "target", "train_n", "train_ic", "train_p", "selected", "hold_n",
                                       "hold_ic", "hold_p", "confirmed"]].head(25).to_string(index=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
