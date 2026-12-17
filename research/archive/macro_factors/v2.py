"""PREREGISTRATION_v2.md: time-shift null, one decision per 24 hourly decision rows, full-sample rank IC.

python -m research.archive.macro_factors.v2            # null check on random walks first, then the real run
python -m research.archive.macro_factors.v2 --skip-null   # real run only (the null check must have passed)
"""
import argparse
import json

import numpy as np
import pandas as pd
from scipy import stats

from .data import load_inputs
from .evaluate import bh_adjust, bonferroni_z
from .features import FEATURES, TARGETS, build
from .run import OUT

STEP = 24            # one decision per 24 hourly decision rows
EMBARGO_POINTS = 24  # sampled points dropped between train and holdout
B = 2000
MIN_SHIFT = 20
Q = 0.10
ALPHA = 0.05
SEED = 0


def sample_points(dec):
    return dec.iloc[::STEP].reset_index(drop=True)


def _rank_corr(x, y):
    rx = stats.rankdata(x)
    ry = stats.rankdata(y)
    if rx.std() == 0 or ry.std() == 0:
        return np.nan
    return float(np.corrcoef(rx, ry)[0, 1])


def shift_p(x, y, ic_real, rng, b=B):
    """Two-sided time-shift p-value. x and y are complete arrays of equal length N; x is circularly shifted by a
    random k in [MIN_SHIFT, N - MIN_SHIFT] against y, b times."""
    n = len(x)
    if n < 2 * MIN_SHIFT + 2 or not np.isfinite(ic_real):
        return np.nan
    rx = stats.rankdata(x)
    ry = stats.rankdata(y)
    if rx.std() == 0 or ry.std() == 0:
        return np.nan
    ks = rng.integers(MIN_SHIFT, n - MIN_SHIFT + 1, size=b)
    null = np.array([np.corrcoef(np.roll(rx, k), ry)[0, 1] for k in ks])
    return (1 + np.sum(np.abs(null) >= abs(ic_real))) / (b + 1)


def _complete(df, f, y):
    d = df[[f, y]].dropna()
    return d[f].to_numpy(), d[y].to_numpy()


def run_pipeline(points, seed=SEED, b=B):
    """points: sampled decision table. Returns the 68-test results and the summary dict."""
    rng = np.random.default_rng(seed)
    cut = points["t"].quantile(0.6)
    train = points[points["t"] < cut]
    hold = points[points["t"] >= points.loc[points["t"] >= cut, "t"].min()]
    hold = hold.iloc[EMBARGO_POINTS:]
    rows = []
    for f in FEATURES:
        for y in TARGETS:
            xt, yt = _complete(train, f, y)
            ic_t = _rank_corr(xt, yt)
            p_t = shift_p(xt, yt, ic_t, rng, b)
            rows.append({"feature": f, "target": y, "train_n": len(xt), "train_ic": ic_t, "train_p": p_t})
    res = pd.DataFrame(rows)
    res["train_q"] = bh_adjust(res["train_p"].values)
    res["sign"] = np.sign(res["train_ic"])
    res["selected"] = (res["train_q"] <= Q) & res["train_ic"].notna()
    k = int(res["selected"].sum())
    alpha_k = ALPHA / k if k else np.nan
    res["hold_n"] = 0
    res["hold_ic"] = np.nan
    res["hold_p"] = np.nan
    res["confirmed"] = False
    for i, r in res[res["selected"]].iterrows():
        xh, yh = _complete(hold, r["feature"], r["target"])
        ic_h = _rank_corr(xh, yh)
        p_h = shift_p(xh, yh, ic_h, rng, b)
        res.loc[i, ["hold_n", "hold_ic", "hold_p"]] = [len(xh), ic_h, p_h]
        res.loc[i, "confirmed"] = bool(np.sign(ic_h) == r["sign"] and np.isfinite(p_h) and p_h < alpha_k)
    summary = {
        "points": int(len(points)), "train_points": int(len(train)), "holdout_points": int(len(hold)),
        "cut": str(cut), "tests": int(len(res)), "selected": k, "confirmed": int(res["confirmed"].sum()),
        "fdr_q": Q, "alpha": ALPHA, "alpha_per_selected": None if not k else alpha_k, "shifts": b, "seed": seed,
    }
    return res, summary


def random_walk_inputs(inp, rng):
    """Every price series comes from ONE random path: H1 closes follow a Gaussian random walk with the real hourly
    volatility; each M1 bar takes the close of the H1 bar containing it (as-of), each D1 bar the last H1 close
    before its close. (Gate attempt 1 randomized H1 only and left the real M1 and D1 bars in place, so
    d1_mom20 and macro_x_ret were not nulls; fixed here, protocol unchanged.)"""
    h = inp["H1"].copy().sort_values("ts").reset_index(drop=True)
    sd = np.log(h["close"]).diff().std()
    close = h["close"].iloc[0] * np.exp(np.cumsum(rng.normal(0, sd, len(h))))
    h["close"] = close
    h["open"] = h["high"] = h["low"] = close
    h_ts = h["ts"].to_numpy()
    h_close = h["close"].to_numpy()

    m1 = inp["M1"].copy()
    idx = np.searchsorted(h_ts, m1["ts"].to_numpy(), side="right") - 1
    m1["close"] = h_close[np.clip(idx, 0, len(h_close) - 1)]
    m1["open"] = m1["high"] = m1["low"] = m1["close"]

    d1 = inp["D1"].copy()
    d_end = np.searchsorted(h_ts, (d1["ts"] + pd.Timedelta(days=1)).to_numpy(), side="left") - 1
    d1["close"] = h_close[np.clip(d_end, 0, len(h_close) - 1)]
    d1["open"] = d1["high"] = d1["low"] = d1["close"]

    out = dict(inp)
    out.update({"H1": h, "M1": m1, "D1": d1})
    return out


def random_walk_points(inp, rng):
    return sample_points(build(random_walk_inputs(inp, rng)))


def null_check(inp, runs=5):
    """Gate before the real run: on random walks, <2 selected and 0 confirmed across the runs."""
    rng = np.random.default_rng(12345)
    out = []
    for i in range(runs):
        res, s = run_pipeline(random_walk_points(inp, rng), seed=SEED + i)
        out.append({"run": i, "selected": s["selected"], "confirmed": s["confirmed"]})
    passed = all(o["selected"] < 2 and o["confirmed"] == 0 for o in out)
    return {"runs": out, "passed": bool(passed)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skip-null", action="store_true")
    a = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    inp = load_inputs()
    if not a.skip_null:
        nc = null_check(inp)
        (OUT / "null_check_v2.json").write_text(json.dumps(nc, indent=2))
        print("null check v2:", json.dumps(nc))
        if not nc["passed"]:
            print("NULL CHECK FAILED: real run not executed (see PREREGISTRATION_v2.md).")
            return 2
    points = sample_points(build(inp))
    res, summary = run_pipeline(points)
    res.to_csv(OUT / "v2_all_tests.csv", index=False)
    (OUT / "v2_results.json").write_text(json.dumps(summary, indent=2, default=float))
    print(json.dumps(summary, indent=2, default=float))
    cols = ["feature", "target", "train_n", "train_ic", "train_p", "train_q", "selected", "hold_n", "hold_ic",
            "hold_p", "confirmed"]
    print(res.sort_values("train_p")[cols].head(25).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
