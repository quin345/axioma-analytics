"""PREREGISTRATION_v6.md, gate only: 2 predictors x 1 target (fwd_ret_24h), v5 lag rule, threshold 0.05/2.

python -m research.archive.macro_factors.v6 --gate-only   (the real run is a separate, later step)
"""
import argparse
import json
import time

import numpy as np

from . import v5
from .data import load_inputs
from .run import OUT
from .v2 import random_walk_points

TARGETS_V6 = ["fwd_ret_24h"]
N_TESTS_V6 = len(v5.PREDICTORS) * len(TARGETS_V6)
P_CRIT_V6 = 0.05 / N_TESTS_V6
NULL_MAX_RATE = 0.05


def run_all_v6(points):
    import pandas as pd
    rows = []
    for x in v5.PREDICTORS:
        for y in TARGETS_V6:
            r = v5.ols_test(points, x, y)
            r.update({"predictor": x, "target": y})
            rows.append(r)
    return pd.DataFrame(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gate-only", action="store_true", required=True)
    ap.parse_args(argv)
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    inp = load_inputs()
    rng = np.random.default_rng(v5.NULL_SEED)
    hits = {f"{x}~{y}": 0 for x in v5.PREDICTORS for y in TARGETS_V6}
    n = v5.NULL_PATHS
    for i in range(n):
        res = run_all_v6(random_walk_points(inp, rng))
        for _, r in res.iterrows():
            if r["p"] < P_CRIT_V6:
                hits[f"{r['predictor']}~{r['target']}"] += 1
        if (i + 1) % 20 == 0:
            print(f"gate {i + 1}/{n} ({time.time() - t0:.0f}s)", flush=True)
    rates = {k: v / n for k, v in hits.items()}
    passed = all(r <= NULL_MAX_RATE for r in rates.values())
    gate = {"paths": n, "p_crit": P_CRIT_V6, "hits": hits, "rejection_rates": rates,
            "max_allowed": NULL_MAX_RATE, "passed": bool(passed)}
    (OUT / "v6_gate.json").write_text(json.dumps(gate, indent=2))
    print("gate:", json.dumps(gate), flush=True)
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
