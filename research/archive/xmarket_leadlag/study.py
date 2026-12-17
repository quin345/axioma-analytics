"""PREREGISTRATION.md: hourly cross-market lead-lag into XAUUSD. Gate first, real run only if the gate passes.

python -m research.archive.xmarket_leadlag.study
Outputs (gitignored, main checkout): research/output/xmarket_leadlag/{hourly.parquet, gate.json, results.csv, summary.json}
"""
import json
import pathlib
import time

import numpy as np
import pandas as pd
import statsmodels.api as sm

OUT = pathlib.Path("/root/axioma-analytics/research/output/xmarket_leadlag")
BROKER, ACCOUNT = "acgmarkets", 49208255
TARGET = "XAUUSD"
OTHERS = ["XAGUSD", "USOIL", "UKOIL", "US500", "US30", "NAS100", "EURUSD", "USDJPY", "GBPUSD", "AUDUSD", "USDCAD",
          "USDCHF"]
Q = 0.10
GATE_PATHS = 100
GATE_MAX = 0.15
ALPHA = 0.05
EMBARGO = pd.Timedelta(hours=24)
SEED_GATE = 7000
SEED_REAL = 7


def load_hourly():
    p = OUT / "hourly.parquet"
    if p.exists():
        return pd.read_parquet(p)
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    fab = Fabric(load_config())
    try:
        rows = fab.query(
            "SELECT symbol, ts, [close] FROM bars.ctrader_ohlcv WHERE broker=? AND account=? AND period='H1' "
            "AND symbol IN (" + ",".join("?" * (len(OTHERS) + 1)) + ") ORDER BY symbol, ts",
            (BROKER, ACCOUNT, TARGET, *OTHERS))
    finally:
        fab.close()
    df = pd.DataFrame(rows, columns=["symbol", "ts", "close"])
    df["t"] = pd.to_datetime(df["ts"]) + pd.Timedelta(hours=1)   # known at close
    wide = df.pivot(index="t", columns="symbol", values="close").sort_index()
    OUT.mkdir(parents=True, exist_ok=True)
    wide.to_parquet(p)
    return wide


def build(wide):
    grid = pd.date_range(wide.index.min(), wide.index.max(), freq="1h")
    w = wide.reindex(grid)
    logc = np.log(w)
    rets = logc.diff(1)
    d = pd.DataFrame(index=grid)
    for s in OTHERS:
        d[f"r_{s}_1h"] = rets[s]
    d["r_XAUUSD_1h"] = rets[TARGET]
    d["fwd_1h"] = logc[TARGET].shift(-1) - logc[TARGET]
    d["fwd_4h"] = logc[TARGET].shift(-4) - logc[TARGET]
    d = d.dropna(subset=["fwd_1h"])
    d.index.name = "t"
    d = d.reset_index()
    d["day"] = d["t"].dt.normalize()
    d["hour"] = d["t"].dt.hour
    return d


PREDICTORS = [f"r_{s}_1h" for s in OTHERS] + ["r_XAUUSD_1h"]
TARGETS = ["fwd_1h", "fwd_4h"]


def nw_lags(n):
    return int(np.floor(4 * (n / 100) ** (2 / 9)))


def ols(sample, x, y):
    s = sample[[x, y]].dropna()
    n = len(s)
    if n < 100 or s[x].std() == 0:
        return {"beta": np.nan, "p": np.nan, "n": n}
    xs = (s[x] - s[x].mean()) / s[x].std()
    ys = (s[y] - s[y].mean()) / s[y].std()
    fit = sm.OLS(ys.to_numpy(), sm.add_constant(xs.to_numpy())).fit(
        cov_type="HAC", cov_kwds={"maxlags": nw_lags(n)})
    return {"beta": float(fit.params[1]), "p": float(fit.pvalues[1]), "n": n}


def bh(p):
    p = np.asarray(p, float)
    q = np.full_like(p, np.nan)
    ok = np.isfinite(p)
    pv = p[ok]
    m = len(pv)
    if m == 0:
        return q
    o = np.argsort(pv)
    r = pv[o] * m / np.arange(1, m + 1)
    r = np.minimum.accumulate(r[::-1])[::-1]
    a = np.empty(m)
    a[o] = np.minimum(r, 1)
    q[ok] = a
    return q


def split(d):
    cut = d["t"].quantile(0.6)
    train = d[d["t"] < cut]
    hold = d[d["t"] >= cut + EMBARGO]
    return train, hold, cut


def train_tests(train):
    rows = []
    for x in PREDICTORS:
        for y in TARGETS:
            r = ols(train, x, y)
            rows.append({"predictor": x, "target": y, "train_beta": r["beta"], "train_p": r["p"], "train_n": r["n"]})
    res = pd.DataFrame(rows)
    res["train_q"] = bh(res["train_p"].values)
    res["selected"] = (res["train_q"] <= Q) & res["train_beta"].notna()
    return res


def permute_days(d, rng):
    """Move each day's target block to another day, aligned on hour of day: the within-day shape of the target is
    kept, the link to the predictors is broken."""
    days = d["day"].unique()
    perm = dict(zip(days, rng.permutation(days)))
    key = d.assign(src_day=d["day"].map(perm))
    lookup = d.set_index(["day", "hour"])[["fwd_1h", "fwd_4h"]]
    new = key.set_index(["src_day", "hour"]).index
    vals = lookup.reindex(new)
    out = d.copy()
    out["fwd_1h"] = vals["fwd_1h"].to_numpy()
    out["fwd_4h"] = vals["fwd_4h"].to_numpy()
    return out


def main():
    t0 = time.time()
    d = build(load_hourly())
    train, hold, cut = split(d)
    print(f"hourly rows {len(d)} ({d['t'].min()} to {d['t'].max()}); train {len(train)}; holdout {len(hold)}; "
          f"cut {cut}", flush=True)

    # gate: day-block permutation of the target, same selection rule
    rng = np.random.default_rng(SEED_GATE)
    any_sel = 0
    sel_counts = []
    for i in range(GATE_PATHS):
        null_train = permute_days(train, rng)
        n_sel = int(train_tests(null_train)["selected"].sum())
        sel_counts.append(n_sel)
        any_sel += n_sel > 0
        if (i + 1) % 20 == 0:
            print(f"gate {i + 1}/{GATE_PATHS} ({time.time() - t0:.0f}s)", flush=True)
    rate = any_sel / GATE_PATHS
    gate = {"paths": GATE_PATHS, "paths_with_selection": int(any_sel), "rate": rate, "max_allowed": GATE_MAX,
            "selections_per_path": sel_counts, "passed": bool(rate <= GATE_MAX)}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "gate.json").write_text(json.dumps(gate, indent=2))
    print("gate:", json.dumps(gate), flush=True)
    if not gate["passed"]:
        print("GATE FAILED: real run not executed (see PREREGISTRATION.md).", flush=True)
        return 2

    # real run
    res = train_tests(train)
    res["sign"] = np.sign(res["train_beta"])
    k = int(res["selected"].sum())
    alpha_k = ALPHA / k if k else np.nan
    res["hold_beta"] = np.nan
    res["hold_p"] = np.nan
    res["hold_n"] = 0
    res["confirmed"] = False
    for i, r in res[res["selected"]].iterrows():
        h = ols(hold, r["predictor"], r["target"])
        res.loc[i, ["hold_beta", "hold_p", "hold_n"]] = [h["beta"], h["p"], h["n"]]
        res.loc[i, "confirmed"] = bool(np.sign(h["beta"]) == r["sign"] and h["p"] < alpha_k)
    res.to_csv(OUT / "results.csv", index=False)
    summary = {"hourly_rows": int(len(d)), "train_rows": int(len(train)), "holdout_rows": int(len(hold)),
               "cut": str(cut), "tests": int(len(res)), "selected": k, "confirmed": int(res["confirmed"].sum()),
               "gate": gate}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=float))
    print(json.dumps({k2: summary[k2] for k2 in ("hourly_rows", "selected", "confirmed")}), flush=True)
    print(res.sort_values("train_p").to_string(index=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
