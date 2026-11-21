"""F7 robustness: every F7 (feature, target) on closures, by closure type and by period (before /
after 2026-05-15, when the index stopped freezing during closures). Descriptive only.

    python research/binance_wide/f7split.py research/output/binance_wide/<tier>
"""
import pathlib
import sys

import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance_wide"

from . import stats as S   # noqa: E402

PAIRS = [("cl_bn_ret", "gap"), ("cl_xag_ret", "gap"), ("cl_paxg_ret", "gap"), ("cl_btc_ret", "gap"),
         ("cl_tfi", "gap"), ("cl_resid", "drift_5"), ("cl_resid", "drift_15"), ("cl_resid", "drift_60"),
         ("ro_basis", "drift_5"), ("ro_basis", "drift_15"), ("ro_basis", "drift_60"), ("cl_bn_rv", "absgap"),
         ("cl_bn_rv", "rv_reopen_15"), ("cl_bn_rv", "spr_reopen_5")]


def main(d):
    d = pathlib.Path(d)
    D = pd.read_csv(d / "closures.csv")
    D["period"] = np.where(D["t_open"] < pd.Timestamp("2026-05-15").value // 1000, "pre-2026-05-15", "post")
    rows = []
    for v, t in PAIRS:
        if t not in D or D[t].notna().sum() == 0:
            continue
        for typ in ("weekend", "break"):
            for per in ("all", "pre-2026-05-15", "post"):
                x = D[(D["type"] == typ) & ((D["period"] == per) | (per == "all"))]
                r = S.event_test(x, v, t, n_boot=500)
                rows.append({"feature": v, "target": t, "type": typ, "period": per, **r})
    out = pd.DataFrame(rows)
    out.to_csv(d / "f7_split.csv", index=False)
    return out


if __name__ == "__main__":
    print(main(sys.argv[1]).round(3).to_string())
