"""Binance-wide hypotheses vs the XAUUSD CFD: build, screen, validate, report.

    export DB_PATH=/root/axioma-analytics/webapp/data/axioma.db \
           LEADLAG_CACHE=/root/axioma-analytics/research/leadlag/cache \
           LEADLAG_ENV_FILE=/root/axioma-analytics/.env
    nice -n 10 venv/bin/python research/binance_wide/run.py --tier proxy     # Tier A-proxy (index target)
    nice -n 10 venv/bin/python research/binance_wide/run.py --tier explore   # 2026-11-05..19, Kusto CFD
    nice -n 10 venv/bin/python research/binance_wide/run.py --tier cfd       # Tier A on ct_tick (QuestDB)
    nice -n 10 venv/bin/python research/binance_wide/confirm.py --seal confirm_v1.json   # Tier B

Read-only everywhere (archives, Kusto, QuestDB SELECTs, SQLite mode=ro). Caps its own address
space (--max-mem-gb, default 8) because this host is production.
"""
import argparse
import json
import pathlib
import resource
import sys
import time

import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance_wide"

from . import panel as Pn          # noqa: E402
from . import screen as Sc         # noqa: E402
from . import stats as S           # noqa: E402
from .own import CfdQuotes, ProxyIndex   # noqa: E402
from .registry import DISCOVERY, EXPLORE, PREREGISTERED_ON, TIER_A, VALIDATION, HYPOTHESES   # noqa: E402

RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[1]
US = 1_000_000


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def slice_rows(P, a, b, col="T"):
    lo = pd.Timestamp(a).value // 1000
    hi = (pd.Timestamp(b) + pd.Timedelta(days=1)).value // 1000
    return P[(P[col] >= lo) & (P[col] < hi)].reset_index(drop=True)


def feature_cols():
    cols = []
    for h in HYPOTHESES:
        if h.kind in ("panel",):
            cols += [v for v in h.variants if v not in cols]
    return cols


def build(args):
    if args.tier == "proxy":
        start, end = args.start or TIER_A[0], args.end or TIER_A[1]
        m, F, X = Pn.binance_inputs(start, end, "proxy", log=log)
        own = ProxyIndex(m, X["idx_close"])
    elif args.tier in ("explore", "cfd"):
        start = args.start or (EXPLORE[0] if args.tier == "explore" else TIER_A[0])
        end = args.end or ("2026-11-19" if args.tier == "explore" else TIER_A[1])
        m, F, X = Pn.binance_inputs(start, end, args.tier, log=log)
        if args.tier == "explore":
            from leadlag import kusto, prep
            raw = kusto.load_cfd(args.broker, pd.Timestamp(start) - pd.Timedelta(days=1), end)
            q = prep.clean_cfd(raw, "last")
        else:
            return build_cfd_monthly(args, m, F, X, start, end)
        log(f"CFD quotes: {len(q)}")
        own = CfdQuotes(m, q)
    else:
        raise SystemExit("use confirm.py for --tier confirm")
    log(f"own closures: {len(own.cl)}")
    P = Pn.build_panel(m, F, X, own, start, end)
    D7 = Pn.closures(m, F, X, own, start, end)
    DF = Pn.funding_events(m, F, own, start, end)
    log(f"panel rows {len(P)}, closures {len(D7)}, funding events {len(DF)}")
    return m, F, X, own, P, D7, DF, (start, end)


def build_cfd_monthly(args, m, F, X, start, end, warm_days=3):
    """Tier A-cfd: ct_tick quotes month by month (a year of quotes does not fit the memory cap).
    Each month is built with `warm_days` of earlier quotes for the rolling own-price features; the
    seasonal vol control (20 previous days) is recomputed on the concatenated panel."""
    from . import ctick
    from .own import _seas
    parts, d7, dfs, n_cl, n_q = [], [], [], 0, 0
    months = pd.date_range(pd.Timestamp(start).replace(day=1), pd.Timestamp(end), freq="MS")
    for ms in months:
        a = max(ms, pd.Timestamp(start))
        b = min(ms + pd.offsets.MonthEnd(0), pd.Timestamp(end))
        w0 = a - pd.Timedelta(days=warm_days)
        q = ctick.quotes(args.broker, w0, b + pd.Timedelta(days=1))
        if len(q) == 0:
            log(f"{ms:%Y-%m}: no ct_tick rows")
            continue
        sel = (m >= w0.value // 1000 // 60_000_000) & (m < (b + pd.Timedelta(days=1)).value // 1000 // 60_000_000)
        mm = m[sel]
        Fm = F.iloc[np.flatnonzero(sel)]
        Xm = {k: (v[sel] if isinstance(v, np.ndarray) else v) for k, v in X.items()}
        Xm["closes"] = {k: v[sel] for k, v in X["closes"].items()}
        own = CfdQuotes(mm, q)
        parts.append(Pn.build_panel(mm, Fm, Xm, own, a, b))
        d7.append(Pn.closures(mm, Fm, Xm, own, a, b))
        dfs.append(Pn.funding_events(mm, Fm, own, a, b))
        n_cl += len(own.cl)
        n_q += len(q)
        log(f"{ms:%Y-%m}: quotes {len(q)}, panel rows {len(parts[-1])}, closures {len(d7[-1])}")
        del q, own
    P = pd.concat(parts, ignore_index=True)
    P["seas_vol"] = _seas(P["own_absret_1"].to_numpy(), P["m"].to_numpy())
    D7 = pd.concat(d7, ignore_index=True)
    DF = pd.concat(dfs, ignore_index=True)
    log(f"CFD quotes {n_q}; closures {len(D7)}; panel rows {len(P)}")
    return m, F, X, None, P, D7, DF, (start, end)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tier", choices=("explore", "proxy", "cfd"), required=True)
    ap.add_argument("--broker", default="acgmarkets", choices=("acgmarkets", "icmarketssc"))
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--out")
    ap.add_argument("--stale1", action="store_true", help="also rerun the candidates with stale-by-one-bucket features")
    ap.add_argument("--db", default=None, help="axioma.db (read-only; default research config db_path)")
    ap.add_argument("--no-overlay", action="store_true")
    ap.add_argument("--max-mem-gb", type=float, default=8.0)
    args = ap.parse_args(argv)
    cap = int(args.max_mem_gb * 2 ** 30)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    out = pathlib.Path(args.out or RESEARCH_DIR / "output" / "binance_wide" / args.tier)
    out.mkdir(parents=True, exist_ok=True)
    log(f"pre-registration {PREREGISTERED_ON}; tier {args.tier}")
    m, F, X, own, P, D7, DF, (start, end) = build(args)
    res = {"tier": args.tier, "broker": args.broker if args.tier != "proxy" else "index (proxy)",
           "window": [start, end], "panel_rows": len(P), "closures": D7["type"].value_counts().to_dict() if len(D7) else {},
           "funding_events": len(DF), "days": int(P["day"].nunique())}
    D7.to_csv(out / "closures.csv", index=False)
    cov = P.groupby("month").agg(rows=("T", "size"), days=("day", "nunique"))
    cov.to_csv(out / "coverage.csv")
    fc = [c for c in feature_cols() if c in P]
    res["meff_features"] = S.li_ji_meff(P[fc].sample(min(len(P), 200_000), random_state=0).to_numpy(float))
    res["n_features"] = len(fc)
    res["feature_nan_share"] = {c: float(P[c].isna().mean()) for c in fc}
    if args.tier == "explore":
        T = Sc.screen(P, D7, DF, args.tier, log=log)
        H = Sc.hierarchy(T)
        T.to_csv(out / "cells.csv", index=False)
        H.to_csv(out / "hypotheses.csv", index=False)
        res["fidelity"] = fidelity(P, X, m)
        if not args.no_overlay:
            from . import overlay as O
            if args.db is None:
                sys.path.insert(0, str(RESEARCH_DIR))
                import config as rconfig
                args.db = str(rconfig.db_path())
            ov, trades, _ = O.run_all(args.broker, start, end, args.db, args.tier, log=log)
            ov.to_csv(out / "overlays.csv", index=False)
            for k, v in trades.items():
                v.to_csv(out / f"trades_{k}.csv", index=False)
            res["overlays"] = ov.to_dict("records")
    else:
        Pd, Pv = slice_rows(P, *DISCOVERY), slice_rows(P, *VALIDATION)
        D7d, D7v = slice_rows(D7, *DISCOVERY, col="t_open"), slice_rows(D7, *VALIDATION, col="t_open")
        DFd, DFv = slice_rows(DF, *DISCOVERY, col="S"), slice_rows(DF, *VALIDATION, col="S")
        res["split"] = {"discovery": DISCOVERY, "validation": VALIDATION, "disc_rows": len(Pd), "val_rows": len(Pv),
                        "disc_closures": D7d["type"].value_counts().to_dict() if len(D7d) else {},
                        "val_closures": D7v["type"].value_counts().to_dict() if len(D7v) else {}}
        log("screen (discovery)")
        T = Sc.screen(Pd, D7d, DFd, args.tier, log=log)
        H = Sc.hierarchy(T)
        log("validation of frozen best cells")
        H = Sc.validate(H, T, Pd, Pv, D7v, DFv, P)
        T.to_csv(out / "cells_discovery.csv", index=False)
        H.to_csv(out / "hypotheses.csv", index=False)
        if args.stale1 and own is not None:
            res["stale1"] = stale1_check(m, F, X, own, start, end, H)
        elif args.stale1:
            res["stale1"] = stale1_from_features(P, F, H)
    res["n_cells"] = len(T)
    res["n_hypotheses_scored"] = int((H["cells"] > 0).sum())
    res["meff_cells"] = cells_meff(T)
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str))
    from . import report
    report.write(out, res, T, H, D7)
    log(f"wrote {out}")


def stale1_from_features(P, F, H):
    """Stale-by-one-bucket check for Binance-only features (the panel rows' bucket m - 1 values)."""
    G = Pn.stale1(F)
    Pv = slice_rows(P, *VALIDATION)
    rows = []
    for _, h in H[H["candidate"].fillna(False) & (H["best_src"] == "panel")].iterrows():
        v = h["best_variant"]
        if v not in G:
            rows.append({"hyp": h["hyp"], "note": "own-price feature: not recomputed"})
            continue
        x = G[v].reindex(Pv["m"].to_numpy()).to_numpy(float) * h["frozen_sign"]
        tk = h["best_target"].rsplit("_", 1)[0]
        r = S.panel_test(Pv.assign(**{v: x}), v, h["best_target"], Sc.controls_for(tk), 1)
        rows.append({"hyp": h["hyp"], "val_stat_stale1": r.get("pic"), "val_t_stale1": r.get("pic_t")})
    return rows


def cells_meff(T):
    return {"cells": int(T["t"].notna().sum()),
            "hypotheses": int(T.loc[T["t"].notna(), "hyp"].nunique())}


def fidelity(P, X, m):
    """Index vs CFD at 1 minute on the explore tier: return correlation and lead/lag."""
    idx = np.log(X["idx_close"])
    k = np.searchsorted(m, P["m"].to_numpy())
    r_idx = np.r_[np.nan, np.diff(idx)][k] * 1e4
    r_own = P["own_ret_1"].to_numpy()
    out = {}
    d = pd.DataFrame({"i": r_idx, "o": r_own}).dropna()
    out["corr_1m"] = float(d["i"].corr(d["o"]))
    for lag in (-2, -1, 1, 2):
        r_l = np.r_[np.nan, np.diff(idx)][np.clip(k - lag, 0, None)] * 1e4
        dd = pd.DataFrame({"i": r_l, "o": r_own}).dropna()
        out[f"corr_idx_lag{lag}"] = float(dd["i"].corr(dd["o"]))
    out["sd_idx_minus_cfd_1m_bp"] = float(np.nanstd(r_idx - r_own))
    out["sd_cfd_1m_bp"] = float(np.nanstd(r_own))
    return out


def stale1_check(m, F, X, own, start, end, H):
    G = Pn.stale1(F)
    P2 = Pn.build_panel(m, G, X, own, start, end)
    Pv = slice_rows(P2, *VALIDATION)
    rows = []
    for _, h in H[H["candidate"].fillna(False) & (H["best_src"] == "panel")].iterrows():
        from .registry import BY_KEY
        tk = h["best_target"].rsplit("_", 1)[0]
        r = S.panel_test(Pv.assign(**{h["best_variant"]: Pv[h["best_variant"]] * h["frozen_sign"]}),
                         h["best_variant"], h["best_target"], Sc.controls_for(tk), 1)
        rows.append({"hyp": h["hyp"], "val_stat_stale1": r.get("pic"), "val_t_stale1": r.get("pic_t")})
    return rows


if __name__ == "__main__":
    main()
