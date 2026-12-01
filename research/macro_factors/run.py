"""python -m research.macro_factors.run [--refresh]

Runs PREREGISTRATION.md: builds the decision table, splits train / holdout (24 H1-bar embargo), runs the 68 train
tests (17 features x 4 targets), selects by BH q <= 0.10, confirms on the holdout once, runs the 30-day placebo.
Writes research/output/macro_factors/{all_tests.csv, results.json, decision_table.parquet}."""
import argparse
import json
import pathlib

import numpy as np
import pandas as pd

from .data import load_inputs
from .evaluate import bh_adjust, block_ic, bonferroni_z, summarize
from .features import FEATURES, TARGETS, build

OUT = pathlib.Path(__file__).resolve().parents[2] / "research" / "output" / "macro_factors"
ALPHA = 0.05
Q = 0.10
EMBARGO = pd.Timedelta(hours=24)
PLACEBO_SHIFT = pd.Timedelta(days=30)


def split(dec):
    cut = dec["t"].quantile(0.6)
    train = dec[dec["t"] < cut]
    hold = dec[dec["t"] >= cut + EMBARGO]
    return train, hold, cut


def run_tests(train):
    rows = []
    for f in FEATURES:
        for y in TARGETS:
            s = summarize(block_ic(train, f, y))
            rows.append({"feature": f, "target": y, "train_ic": s["ic"], "train_t": s["t"], "train_p": s["p"],
                         "train_blocks": s["blocks"]})
    res = pd.DataFrame(rows)
    res["train_q"] = bh_adjust(res["train_p"].values)
    res["sign"] = np.sign(res["train_ic"])
    res["selected"] = (res["train_q"] <= Q) & res["train_ic"].notna()
    return res


def holdout(res, hold, dec):
    k = int(res["selected"].sum())
    zcrit = bonferroni_z(ALPHA, k)
    res["hold_ic"] = np.nan
    res["hold_t"] = np.nan
    res["hold_p"] = np.nan
    res["hold_blocks"] = 0
    res["placebo_ic"] = np.nan
    res["placebo_t"] = np.nan
    res["confirmed"] = False
    for i, r in res.iterrows():
        s = summarize(block_ic(hold, r["feature"], r["target"]))
        res.loc[i, ["hold_ic", "hold_t", "hold_p", "hold_blocks"]] = [s["ic"], s["t"], s["p"], s["blocks"]]
        if r["selected"]:
            # placebo: the feature as it was 30 calendar days earlier (timing link broken), same holdout rows
            src = dec[["t", r["feature"]]].dropna().sort_values("t")
            q = hold[["t", r["target"]]].copy()
            q["t_back"] = q["t"] - PLACEBO_SHIFT
            q = q.sort_values("t_back")
            m = pd.merge_asof(q, src.rename(columns={"t": "t_src"}), left_on="t_back", right_on="t_src",
                              direction="backward")
            m = m.assign(**{r["feature"]: m[r["feature"]]}).set_index(q.index)
            hp = hold.copy()
            hp[r["feature"]] = m.loc[hp.index, r["feature"]].values
            pl = summarize(block_ic(hp, r["feature"], r["target"]))
            res.loc[i, ["placebo_ic", "placebo_t"]] = [pl["ic"], pl["t"]]
            same_sign = np.sign(s["ic"]) == r["sign"]
            res.loc[i, "confirmed"] = bool(same_sign and np.isfinite(s["t"]) and abs(s["t"]) > zcrit)
    return res, k, zcrit


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--refresh", action="store_true", help="re-read Fabric instead of the parquet cache")
    a = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)

    inputs = load_inputs(refresh=a.refresh)
    dec = build(inputs)
    dec.to_parquet(OUT / "decision_table.parquet")
    train, hold, cut = split(dec)
    print(f"decision rows {len(dec)} from {dec['t'].min()} to {dec['t'].max()}; train {len(train)} "
          f"(t < {cut}); holdout {len(hold)} (t >= {cut + EMBARGO})")

    res = run_tests(train)
    res, k, zcrit = holdout(res, hold, dec)
    res.to_csv(OUT / "all_tests.csv", index=False)
    summary = {
        "decision_rows": int(len(dec)), "train_rows": int(len(train)), "holdout_rows": int(len(hold)),
        "cut": str(cut), "embargo_hours": 24, "tests": int(len(res)), "selected": k,
        "bonferroni_z": float(zcrit), "confirmed": int(res["confirmed"].sum()),
        "fdr_q": Q, "alpha": ALPHA, "placebo_shift_days": 30,
    }
    (OUT / "results.json").write_text(json.dumps(summary, indent=2, default=float))
    pd.set_option("display.width", 220)
    print(json.dumps(summary, indent=2))
    cols = ["feature", "target", "train_ic", "train_t", "train_q", "selected", "hold_ic", "hold_t", "confirmed",
            "placebo_ic"]
    print(res.sort_values("train_q")[cols].head(20).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
