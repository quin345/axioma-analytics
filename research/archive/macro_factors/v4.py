"""PREREGISTRATION_v4.md: two fixed predictors, standardised OLS with Newey-West (HAC, 2 lags), no search.

python -m research.archive.macro_factors.v4     (null check on 200 random paths, then the real run if the gate passes)
"""
import json
import time

import numpy as np
import pandas as pd
import statsmodels.api as sm

from .data import load_inputs
from .features import build
from .run import OUT
from .v2 import random_walk_points, sample_points

PREDICTORS = ["vix_chg1", "ret_24h"]
TARGETS = ["fwd_ret_24h", "fwd_absret_24h"]
ALPHA = 0.05
N_TESTS = len(PREDICTORS) * len(TARGETS)
P_CRIT = ALPHA / N_TESTS
NULL_PATHS = 200
NULL_MAX_RATE = 0.05
NW_LAGS = 2
NULL_SEED = 20260101


def ols_test(d, x, y):
    """Standardised OLS of y on x with Newey-West SE. Returns beta (per 1 sd of x), se, p, n, sign halves."""
    d = d[["t", x, y]].dropna().sort_values("t")
    n = len(d)
    if n < 30:
        return {"beta": np.nan, "se": np.nan, "p": np.nan, "n": n, "beta_h1": np.nan, "beta_h2": np.nan}
    xs = (d[x] - d[x].mean()) / d[x].std()
    X = sm.add_constant(xs.to_numpy())
    fit = sm.OLS(d[y].to_numpy(), X).fit(cov_type="HAC", cov_kwds={"maxlags": NW_LAGS})
    half = n // 2
    def beta_of(part):
        xp = (part[x] - part[x].mean()) / part[x].std()
        return float(np.polyfit(xp.to_numpy(), part[y].to_numpy(), 1)[0])
    return {"beta": float(fit.params[1]), "se": float(fit.bse[1]), "p": float(fit.pvalues[1]), "n": n,
            "beta_h1": beta_of(d.iloc[:half]), "beta_h2": beta_of(d.iloc[half:])}


def run_all(points):
    rows = []
    for x in PREDICTORS:
        for y in TARGETS:
            r = ols_test(points, x, y)
            r.update({"predictor": x, "target": y})
            rows.append(r)
    return pd.DataFrame(rows)


def main():
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    inp = load_inputs()

    # null check
    rng = np.random.default_rng(NULL_SEED)
    hits = {f"{x}~{y}": 0 for x in PREDICTORS for y in TARGETS}
    for i in range(NULL_PATHS):
        res = run_all(random_walk_points(inp, rng))
        for _, r in res.iterrows():
            if r["p"] < P_CRIT:
                hits[f"{r['predictor']}~{r['target']}"] += 1
        if (i + 1) % 20 == 0:
            print(f"null {i + 1}/{NULL_PATHS} ({time.time() - t0:.0f}s)", flush=True)
    rates = {k: v / NULL_PATHS for k, v in hits.items()}
    passed = all(r <= NULL_MAX_RATE for r in rates.values())
    null = {"paths": NULL_PATHS, "p_crit": P_CRIT, "rejection_rates": rates, "max_allowed": NULL_MAX_RATE,
            "passed": bool(passed)}
    (OUT / "v4_null_check.json").write_text(json.dumps(null, indent=2))
    print("null check:", json.dumps(null), flush=True)
    if not passed:
        print("NULL CHECK FAILED: real run not executed (see PREREGISTRATION_v4.md).", flush=True)
        return 2

    # real run
    points = sample_points(build(inp))
    res = run_all(points)
    res["p_crit"] = P_CRIT
    res["significant"] = res["p"] < P_CRIT
    res["stable_sign"] = np.sign(res["beta_h1"]) == np.sign(res["beta_h2"])
    res["supported"] = res["significant"] & res["stable_sign"]
    res.to_csv(OUT / "v4_results.csv", index=False)
    summary = {"sampled_points": int(len(points)), "tests": N_TESTS, "p_crit": P_CRIT,
               "supported": int(res["supported"].sum()), "null": null}
    (OUT / "v4_summary.json").write_text(json.dumps(summary, indent=2, default=float))
    print(json.dumps({"sampled_points": summary["sampled_points"], "supported": summary["supported"]}), flush=True)
    print(res.to_string(index=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
