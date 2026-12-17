"""PREREGISTRATION.md: hourly lead-lag between all 43 acgmarkets .pro instruments. Gate first, real run only if it passes.

python -m research.archive.xmarket_all.study
Outputs (gitignored, main checkout): research/output/xmarket_all/{hourly.parquet, gate.json, results.csv, summary.json}
"""
import json
import pathlib
import time
from math import erf, sqrt

import numpy as np
import pandas as pd

OUT = pathlib.Path("/root/axioma-analytics/research/output/xmarket_all")
BROKER, ACCOUNT = "acgmarkets", 49208255
SYMBOLS = ("AUDCAD AUDCHF AUDJPY AUDNZD AUDUSD CADCHF CADJPY CHFJPY EURAUD EURCAD EURCHF EURGBP EURJPY EURNZD EURUSD "
           "EUSTX50 GBPAUD GBPCAD GBPCHF GBPJPY GBPNZD GBPSGD GBPUSD GER30 HK50 JPN225 NAS100 NZDCAD NZDCHF NZDJPY "
           "NZDUSD UK100 UKOIL US30 US500 USDCAD USDCHF USDHKD USDJPY USDSGD USOIL XAGUSD XAUUSD").split()
Q = 0.10
ALPHA = 0.05
MIN_TRAIN_ROWS = 3000
GATE_PATHS = 100
GATE_MAX = 0.15
EMBARGO = pd.Timedelta(hours=24)
SEED_GATE = 9000


def load_wide():
    p = OUT / "hourly.parquet"
    if p.exists():
        return pd.read_parquet(p)
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    fab = Fabric(load_config())
    try:
        rows = fab.query(
            "SELECT symbol, ts, [close] FROM bars.ctrader_ohlcv WHERE broker=? AND account=? AND period='H1' "
            "AND symbol IN (" + ",".join("?" * len(SYMBOLS)) + ") ORDER BY symbol, ts",
            (BROKER, ACCOUNT, *SYMBOLS))
    finally:
        fab.close()
    df = pd.DataFrame(rows, columns=["symbol", "ts", "close"])
    df["t"] = pd.to_datetime(df["ts"]) + pd.Timedelta(hours=1)
    wide = df.pivot(index="t", columns="symbol", values="close").sort_index()
    OUT.mkdir(parents=True, exist_ok=True)
    wide.to_parquet(p)
    return wide


def matrices(wide):
    grid = pd.date_range(wide.index.min(), wide.index.max(), freq="1h")
    w = wide.reindex(grid)[list(SYMBOLS)]
    logc = np.log(w.to_numpy())
    R = np.full_like(logc, np.nan)
    R[1:] = logc[1:] - logc[:-1]
    F = np.full_like(logc, np.nan)
    F[:-1] = logc[1:] - logc[:-1]
    return grid, R, F


def nw_test(x, y):
    """Standardised OLS slope of y on x (sample = finite rows) with Newey-West SE (Bartlett, L lags). Returns (beta, p, n)."""
    n = len(x)
    if n < MIN_TRAIN_ROWS:
        return np.nan, np.nan, n
    xs = (x - x.mean()) / x.std()
    ys = (y - y.mean()) / y.std()
    beta = float(np.mean(xs * ys))
    u = ys - beta * xs
    s = xs * u
    L = int(np.floor(4 * (n / 100) ** (2 / 9)))
    var = np.mean(s * s)
    for k in range(1, L + 1):
        gk = np.mean(s[k:] * s[:-k])
        var += 2 * (1 - k / (L + 1)) * gk
    se = np.sqrt(max(var, 1e-300) / n)
    z = beta / se
    p = 2 * (1 - 0.5 * (1 + erf(abs(z) / sqrt(2))))
    return beta, p, n


def pair_tests(R, F, mask):
    """All target j x predictor i tests on rows where mask holds. Returns long DataFrame."""
    m = len(SYMBOLS)
    rows = []
    for j in range(m):
        y_all = F[:, j]
        for i in range(m):
            x_all = R[:, i]
            ok = mask & np.isfinite(y_all) & np.isfinite(x_all)
            beta, p, n = nw_test(x_all[ok], y_all[ok])
            rows.append((SYMBOLS[i], SYMBOLS[j], i, j, beta, p, n))
    return pd.DataFrame(rows, columns=["predictor", "target", "i", "j", "beta", "p", "n"])


def bh(p):
    p = np.asarray(p, float)
    q = np.full_like(p, np.nan)
    ok = np.isfinite(p)
    pv = p[ok]
    k = len(pv)
    if k == 0:
        return q
    o = np.argsort(pv)
    r = pv[o] * k / np.arange(1, k + 1)
    r = np.minimum.accumulate(r[::-1])[::-1]
    a = np.empty(k)
    a[o] = np.minimum(r, 1)
    q[ok] = a
    return q


def select(res):
    res = res.copy()
    tested = res["p"].notna()
    res["q"] = np.nan
    res.loc[tested, "q"] = bh(res.loc[tested, "p"].values)
    res["selected"] = (res["q"] <= Q) & res["beta"].notna()
    return res


def permute_train_days(grid, F, train_mask, rng):
    """Day-block permutation of the target matrix within the train sample: each day's hour-of-day profile of every
    target is moved to another train day. Predictors are not touched."""
    t = grid
    day = t.normalize()
    hour = t.hour
    days = np.unique(day[train_mask])
    di = np.searchsorted(days, day)
    valid = train_mask & (di < len(days)) & (day.isin(days))
    arr = np.full((len(days), 24, F.shape[1]), np.nan)
    rows = np.where(valid)[0]
    arr[di[rows], hour[rows]] = F[rows]
    perm = rng.permutation(len(days))
    Fp = F.copy()
    Fp[rows] = arr[perm][di[rows], hour[rows]]
    return Fp


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    wide = load_wide()
    grid, R, F = matrices(wide)
    decision = np.isfinite(F).any(axis=1)
    cut = pd.Series(grid[decision]).quantile(0.6)
    train = (grid < cut) & decision
    hold = (grid >= cut + EMBARGO) & decision
    print(f"grid {len(grid)} hours; decision rows {decision.sum()}; train {train.sum()}; holdout {hold.sum()}; "
          f"cut {cut}", flush=True)

    rng = np.random.default_rng(SEED_GATE)
    counts = []
    for i in range(GATE_PATHS):
        Fp = permute_train_days(grid, F, train, rng)
        res = select(pair_tests(R, Fp, train))
        counts.append(int(res["selected"].sum()))
        if (i + 1) % 10 == 0:
            print(f"gate {i + 1}/{GATE_PATHS} ({time.time() - t0:.0f}s)", flush=True)
    rate = float(np.mean([c > 0 for c in counts]))
    gate = {"paths": GATE_PATHS, "paths_with_selection": int(sum(c > 0 for c in counts)), "rate": rate,
            "max_allowed": GATE_MAX, "selections_per_path": counts, "passed": bool(rate <= GATE_MAX)}
    (OUT / "gate.json").write_text(json.dumps(gate, indent=2))
    print("gate:", json.dumps({k: gate[k] for k in ("paths_with_selection", "rate", "passed")}), flush=True)
    if not gate["passed"]:
        print("GATE FAILED: real run not executed (see PREREGISTRATION.md).", flush=True)
        return 2

    res = select(pair_tests(R, F, train))
    res["sign"] = np.sign(res["beta"])
    k = int(res["selected"].sum())
    alpha_k = ALPHA / k if k else np.nan
    h = pair_tests(R, F, hold)
    res["hold_beta"] = h["beta"].values
    res["hold_p"] = h["p"].values
    res["hold_n"] = h["n"].values
    res["confirmed"] = res["selected"] & (np.sign(res["hold_beta"]) == res["sign"]) & (res["hold_p"] < alpha_k)
    res.to_csv(OUT / "results.csv", index=False)
    summary = {"tested_pairs": int(res["p"].notna().sum()), "selected": k, "confirmed": int(res["confirmed"].sum()),
               "alpha_per_selected": None if not k else alpha_k, "cut": str(cut), "gate": gate}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=float))
    print(json.dumps({x: summary[x] for x in ("tested_pairs", "selected", "confirmed")}), flush=True)
    show = res[res["selected"]].sort_values("q")
    print(show[["predictor", "target", "beta", "p", "q", "hold_beta", "hold_p", "confirmed"]].to_string(index=False),
          flush=True)
    print(f"done in {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
