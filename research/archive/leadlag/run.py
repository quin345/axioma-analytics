"""Lead-lag and order-flow study, end to end. Writes research/output/leadlag/ (results.json,
tables, PNGs, report.md).

    cd research && ../venv/bin/python -m leadlag.run --start 2026-11-05 --end 2026-11-18
    venv/bin/python research/leadlag/run.py --start ... --end ...          # same, from the repo root
    ... --source questdb --start 2026-11-21 --end 2026-11-27               # live L1/L2 (H-OF3/H-OF4)

--source archive  Binance aggTrades/bookDepth from data.binance.vision; Binance mid = touch
                  proxy from trades (no quotes are archived).
--source questdb  Binance bn_book_ticker mid (true L1), bn_agg_trade, bn_book_l5 (bn_book_l2 as a fallback for earlier windows) from the local
                  QuestDB; the trade proxy is kept alongside to measure its delay.
CFD quotes always come from Kusto (agg_dom). Read-only everywhere.
"""
import argparse
import json
import os
import pathlib
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

if __package__ in (None, ""):                       # run as a script
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
    __package__ = "leadlag"

from leadlag import binance_archive as ba          # noqa: E402
from leadlag import flow, kusto, ofi, prep     # noqa: E402
from . import events, hy, vecm, xcorr          # noqa: E402
from .hypotheses import HYPOTHESES           # noqa: E402
from leadlag.paths import OUTPUT_DIR                # noqa: E402

US = prep.US
GRIDS_S = (0.1, 0.25, 1.0, 5.0, 30.0)
warnings.filterwarnings("ignore", category=np.exceptions.ComplexWarning if hasattr(np, "exceptions") else Warning)
warnings.filterwarnings("ignore", message=".*Casting complex values.*")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# --- data -----------------------------------------------------------------------------

def load_data(args):
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    t0 = start.value // 1000
    t1 = (end + pd.Timedelta(days=1)).value // 1000
    raw = kusto.load_cfd(args.broker, start, end)
    D = {"t0": t0, "t1": t1, "raw": raw, "missing": []}
    if args.source == "archive":
        tr, miss = ba.load_range(ba.load_aggtrades_day, start - pd.Timedelta(days=1), end)
        bd, _ = ba.load_range(ba.load_bookdepth_day, start - pd.Timedelta(days=1), end)
        D.update(trades=tr, bookdepth=bd, missing=miss)
        D["bn"] = prep.binance_touch_mid(tr)
        D["bn_label"] = "touch-mid proxy from aggTrades"
    else:
        from leadlag import questdb
        a, b = start - pd.Timedelta(minutes=5), end + pd.Timedelta(days=1)
        tr = questdb.load_aggtrades(a, b)
        bt = questdb.load_book_ticker_compact(a, b)
        l2 = questdb.load_l2_features(a, b)
        D.update(trades=tr, book_ticker=bt, l2=l2, bookdepth=pd.DataFrame(),
                 qdb_coverage=questdb.coverage(),
                 latency={"agg_trade": questdb.latency_diagnostics(tr),
                          "book_ticker": questdb.latency_diagnostics(bt)})
        D["bn"] = prep.bookticker_mid(bt)
        D["bn_proxy"] = prep.binance_touch_mid(tr) if len(tr) else None
        D["bn_label"] = "bn_book_ticker mid (live L1)"
    D["cfd"] = prep.clean_cfd(raw, args.dup_policy)
    D["iv"] = prep.joint_intervals(D["cfd"]["t_us"].to_numpy(), D["bn"]["t_us"].to_numpy(), t0, t1)
    return D


def coverage_table(D):
    iv = D["iv"]
    day = lambda t: pd.Timestamp(int(t), unit="us").date()  # noqa: E731
    rows = {}
    for a, b in iv:                      # joint hours per day (split at midnight)
        x = a
        while x < b:
            nxt = min(b, (x // prep.DAY_US + 1) * prep.DAY_US)
            rows.setdefault(day(x), 0.0)
            rows[day(x)] += (nxt - x) / 3.6e9
            x = nxt
    cfd_n = pd.Series(1, index=pd.to_datetime(D["cfd"]["t_us"], unit="us", utc=True).dt.date).groupby(level=0).sum()
    bn_n = pd.Series(1, index=pd.to_datetime(D["trades"]["t_us"], unit="us", utc=True).dt.date).groupby(level=0).sum()
    out = pd.DataFrame({"joint_hours": pd.Series(rows), "cfd_quotes": cfd_n, "binance_trades": bn_n}).fillna(0)
    out.index.name = "day"
    return out.reset_index()


# --- price lead-lag -----------------------------------------------------------------------

def run_xcorr(D, n_boot):
    res = {}
    c, b = D["cfd"], D["bn"]
    for step in GRIDS_S:
        G = prep.grid_returns(b["t_us"].to_numpy(), b["lmid"].to_numpy(),
                              c["t_us"].to_numpy(), c["lmid"].to_numpy(), D["iv"], int(step * US))
        maxlag = int(round(60 / step))
        lags, C, sxx, syy, blocks = xcorr.block_xcov(G["ra"], G["rb"], G["hour"], maxlag)
        s = xcorr.summarize(lags, step, C, sxx, syy, n_boot=n_boot)
        s["valid_points"] = int(G["valid"].sum())
        res[step] = s
        log(f"xcorr {step}s: peak {s['peak_lag_s']:+.2f}s CI {s['peak_ci_s']} rho0 {s['rho0']:.3f}")
    return res


def _hy_interval(args):
    tx, px, ty, py, iv, lags = args
    return hy.hy_blocks(tx, px, ty, py, iv, lags)


def hy_pooled(x_t, x_lp, y_t, y_lp, iv, lags, workers=6):
    """HY block sums over all intervals (parallel by interval)."""
    jobs = []
    pad = int(np.abs(lags).max()) + 61 * US
    for a, b in iv:
        mx = (x_t >= a - pad) & (x_t <= b + pad)
        my = (y_t >= a - pad) & (y_t <= b + pad)
        jobs.append((x_t[mx], x_lp[mx], y_t[my], y_lp[my], np.array([[a, b]]), lags))
    with ProcessPoolExecutor(workers) as ex:
        parts = list(ex.map(_hy_interval, jobs))
    H = np.concatenate([p[1] for p in parts])
    sxx = np.concatenate([p[2] for p in parts])
    syy = np.concatenate([p[3] for p in parts])
    blk = np.concatenate([p[4] for p in parts])
    # the same hour can appear in two intervals (e.g. a gap inside an hour): merge
    u, inv = np.unique(blk, return_inverse=True)
    Hm = np.zeros((len(u), H.shape[1]))
    np.add.at(Hm, inv, H)
    return lags, Hm, np.bincount(inv, sxx), np.bincount(inv, syy), u


def hy_stability(lags, H, sxx, syy, blocks, n_boot):
    """Peak lag / LLR per day and per session from the same hour blocks."""
    rows = []
    day = blocks * prep.HOUR_US // prep.DAY_US
    sess = prep.session_of(blocks * prep.HOUR_US)
    for kind, key in (("day", day), ("session", sess)):
        for k in pd.unique(key):
            m = key == k
            if m.sum() < 3:
                continue
            s = hy.summarize(lags, H[m], sxx[m], syy[m], n_boot=n_boot)
            label = str(pd.Timestamp(int(k) * prep.DAY_US, unit="us").date()) if kind == "day" else k
            rows.append({"kind": kind, "group": label, "hours": int(m.sum()),
                         "peak_lag_s": s["peak_lag_s"], "peak_ci_lo": s["peak_ci_s"][0],
                         "peak_ci_hi": s["peak_ci_s"][1], "peak_rho": s["peak_rho"],
                         "rho0": s["rho0"], "llr_2s": s["llr_2s"], "llr_10s": s["llr_10s"]})
    return pd.DataFrame(rows)


def run_hy(D, n_boot, workers):
    out = {}
    c, b = D["cfd"], D["bn"]
    bt, bl = b["t_us"].to_numpy(), b["lmid"].to_numpy()
    lags = hy.default_lags_us()
    L, H, sxx, syy, blk = hy_pooled(bt, bl, c["t_us"].to_numpy(), c["lmid"].to_numpy(), D["iv"], lags, workers)
    out["main"] = hy.summarize(L, H, sxx, syy, n_boot=n_boot)
    out["stability"] = hy_stability(L, H, sxx, syy, blk, n_boot=300)
    log(f"HY main: peak {out['main']['peak_lag_s']:+.3f}s CI {out['main']['peak_ci_s']} "
        f"LLR2s {out['main']['llr_2s']:.4f}")
    # robustness variants on a narrower grid (+-3 s, 25 ms)
    vl = np.arange(-3000, 3001, 25) * 1000
    raw = D["raw"]
    variants = {
        "main (dup=last, broker clock)": (D["cfd"], bt, bl),
        "dup=first": (prep.clean_cfd(raw, "first"), bt, bl),
        "dup=spread": (prep.clean_cfd(raw, "spread"), bt, bl),
        "stale filter: ingest lag <= 2 s": (prep.clean_cfd(raw, max_ingest_lag_s=2), bt, bl),
        "CFD clock = ingestion_time()": (prep.clean_cfd(raw, clock="ingest"), bt, bl),
        "CFD stamps shifted +250 ms": (D["cfd"].assign(t_us=D["cfd"]["t_us"] + 250_000), bt, bl),
        "CFD stamps shifted -250 ms": (D["cfd"].assign(t_us=D["cfd"]["t_us"] - 250_000), bt, bl),
    }
    if "trades" in D and len(D["trades"]):
        tm = prep.binance_touch_mid(D["trades"])
        variants["Binance = last trade price"] = (D["cfd"], tm["t_us"].to_numpy(), np.log(tm["last"].to_numpy()))
        if D.get("bn_proxy") is not None:
            variants["Binance = touch proxy (live trades)"] = (D["cfd"], tm["t_us"].to_numpy(), tm["lmid"].to_numpy())
    rows = []
    for name, (cf, xt, xl) in variants.items():
        iv = D["iv"] if "ingestion" not in name else prep.joint_intervals(cf["t_us"].to_numpy(), xt, D["t0"], D["t1"])
        L2, H2, s2x, s2y, _ = hy_pooled(xt, xl, cf["t_us"].to_numpy(), cf["lmid"].to_numpy(), iv, vl, workers)
        s = hy.summarize(L2, H2, s2x, s2y, n_boot=300)
        rows.append({"variant": name, "peak_lag_s": s["peak_lag_s"], "peak_ci": s["peak_ci_s"],
                     "peak_rho": s["peak_rho"], "rho0": s["rho0"], "llr_1s": s["llr_1s"], "llr_2s": s["llr_2s"]})
        log(f"HY variant {name}: {s['peak_lag_s']:+.3f}s")
    out["variants"] = pd.DataFrame(rows)
    return out


def run_vecm(D, steps=(1.0, 5.0)):
    c, b = D["cfd"], D["bn"]
    out = {}
    for step in steps:
        segs = vecm.segment_series(c["t_us"].to_numpy(), c["lmid"].to_numpy(),
                                   b["t_us"].to_numpy(), b["lmid"].to_numpy(), D["iv"], step)
        if not segs:
            continue
        k = vecm.select_lag(segs[0][1], maxlags=30 if step == 1 else 12)["bic"]
        k = max(int(k), 1)
        rows = []
        for t0, y in segs:
            try:
                r = vecm.fit_segment(y, k_ar_diff=k)
            except Exception as e:      # singular segment
                log("vecm segment failed", e)
                continue
            r.update(start=str(pd.Timestamp(t0, unit="us")), hours=round(len(y) * step / 3600, 1), k_ar_diff=k)
            rows.append(r)
        out[step] = pd.DataFrame(rows)
        if rows:
            d = out[step]
            log(f"VECM {step}s k={k}: IS_bn [{d.is_bn_lo.median():.2f},{d.is_bn_hi.median():.2f}] CS_bn {d.cs_bn.median():.2f}")
    return out


def run_events(D, n_boot):
    c, b = D["cfd"], D["bn"]
    ser = {"binance": (b["t_us"].to_numpy(), b["lmid"].to_numpy()),
           "cfd": (c["t_us"].to_numpy(), c["lmid"].to_numpy())}
    off = np.round(np.r_[np.arange(-10, 10, 0.1), np.arange(10, 60.01, 1)], 3)
    out = {}
    for trig, resp in (("binance", "cfd"), ("cfd", "binance")):
        for thr in (2.0, 3.0):
            et, es = events.detect(*ser[trig], D["iv"], thr)
            if len(et) < 5:
                continue
            R = events.paths(et, es, *ser[resp], off)
            T = events.paths(et, es, *ser[trig], off)
            out[(trig, thr)] = events.summarize(off, R, T, n_boot)
            out[(trig, thr)]["trigger_path"] = T.mean(0)
            log(f"events {trig}->{resp} >{thr}bp: n={len(et)} share@0 {out[(trig, thr)]['resp_at_0_share']:.2f}")
    return out


def run_large_trade_events(D, n_boot):
    """H-OF2 event view: CFD and Binance mid around top-1% taker orders and sweeps."""
    ev = ofi.taker_events(D["trades"])
    thr = ofi.expanding_day_threshold(ev, 0.99)
    c, b = D["cfd"], D["bn"]
    off = np.round(np.r_[np.arange(-5, 10, 0.1), np.arange(10, 60.01, 1)], 3)
    out = {}
    for name, mask in (("top1pct", ev["size"].to_numpy() > thr),
                       ("sweep>=3lvl", ev["levels"].to_numpy() >= 3)):
        e = ev[mask]
        t = e["t_us"].to_numpy()
        keep = prep.in_intervals(t - 10 * US, D["iv"]) & prep.in_intervals(t + 60 * US, D["iv"]) \
            & (prep.interval_id(t - 10 * US, D["iv"]) == prep.interval_id(t + 60 * US, D["iv"]))
        t, s = t[keep], e["side"].to_numpy()[keep].astype(float)
        last, sel = -np.inf, []
        for i, x in enumerate(t):          # de-cluster: 5 s
            if x - last >= 5 * US:
                sel.append(i)
                last = x
        t, s = t[sel], s[sel]
        # paths relative to the event time itself (not t - 1 s): base at t
        base_c = prep.prev_tick(c["t_us"].to_numpy(), c["lmid"].to_numpy(), t)
        base_b = prep.prev_tick(b["t_us"].to_numpy(), b["lmid"].to_numpy(), t)
        oo = (off * US).astype("int64")
        Pc = prep.prev_tick(c["t_us"].to_numpy(), c["lmid"].to_numpy(), (t[:, None] + oo).ravel()).reshape(len(t), -1)
        Pb = prep.prev_tick(b["t_us"].to_numpy(), b["lmid"].to_numpy(), (t[:, None] + oo).ravel()).reshape(len(t), -1)
        rc = (Pc - base_c[:, None]) * 1e4 * s[:, None]
        rb = (Pb - base_b[:, None]) * 1e4 * s[:, None]
        mc = np.nanmean(rc, 0)
        se = np.nanstd(rc, 0, ddof=1) / np.sqrt(np.isfinite(rc).sum(0))   # de-clustered events: normal CI
        out[name] = {"n": len(t), "offsets_s": off, "cfd": mc, "bn": np.nanmean(rb, 0),
                     "cfd_lo": mc - 1.96 * se, "cfd_hi": mc + 1.96 * se}
        log(f"large-trade events {name}: n={len(t)}")
    return out


def run_control(args, n_boot, workers):
    """acgmarkets vs icmarketssc on the control day: the measurement noise floor."""
    day = args.control_day
    a = prep.clean_cfd(kusto.load_cfd("acgmarkets", day, day), args.dup_policy)
    i = prep.clean_cfd(kusto.load_cfd("icmarketssc", day, day), args.dup_policy)
    if len(a) < 1000 or len(i) < 1000:
        return None
    t0 = pd.Timestamp(day).value // 1000
    iv = prep.joint_intervals(a["t_us"].to_numpy(), i["t_us"].to_numpy(), t0, t0 + prep.DAY_US)
    lags = hy.default_lags_us()
    L, H, sxx, syy, _ = hy_pooled(a["t_us"].to_numpy(), a["lmid"].to_numpy(), i["t_us"].to_numpy(),
                                  i["lmid"].to_numpy(), iv, lags, workers)
    out = {"day": day, "hours": float(((iv[:, 1] - iv[:, 0]) / 3.6e9).sum()),
           "hy": hy.summarize(L, H, sxx, syy, n_boot=n_boot), "xcorr": {}}
    for step in (0.1, 1.0):
        G = prep.grid_returns(a["t_us"].to_numpy(), a["lmid"].to_numpy(), i["t_us"].to_numpy(),
                              i["lmid"].to_numpy(), iv, int(step * US))
        lg, C, sx, sy, _ = xcorr.block_xcov(G["ra"], G["rb"], G["hour"], int(round(60 / step)))
        out["xcorr"][step] = xcorr.summarize(lg, step, C, sx, sy, n_boot=n_boot)
    mids = pd.DataFrame({"t": iv[0, 0] + np.arange(0, int((iv[0, 1] - iv[0, 0]) // US)) * US})
    da = np.exp(prep.prev_tick(a["t_us"].to_numpy(), a["lmid"].to_numpy(), mids["t"].to_numpy()))
    di = np.exp(prep.prev_tick(i["t_us"].to_numpy(), i["lmid"].to_numpy(), mids["t"].to_numpy()))
    out["mid_diff_usd"] = {q: float(np.nanquantile(da - di, q)) for q in (0.01, 0.5, 0.99)}
    out["spread_usd"] = {"acgmarkets": float(a["spread"].median()), "icmarketssc": float(i["spread"].median())}
    log(f"control acg vs icm: HY peak {out['hy']['peak_lag_s']:+.3f}s CI {out['hy']['peak_ci_s']}")
    return out


def run_gaps(D):
    """Side study: CFD closures (daily break, weekend) vs Binance's move over the closure."""
    c, b = D["cfd"], D["bn"]
    t = c["t_us"].to_numpy()
    k = np.flatnonzero(np.diff(t) > 30 * 60 * US)
    rows = []
    for j in k:
        close_t, open_t = t[j], t[j + 1]
        cfd_close = c["mid"].iloc[j]
        cfd_open = float(np.exp(prep.prev_tick(t, c["lmid"].to_numpy(), np.array([open_t + 60 * US]))[0]))
        bn_close = float(np.exp(prep.prev_tick(b["t_us"].to_numpy(), b["lmid"].to_numpy(), np.array([close_t]))[0]))
        bn_open = float(np.exp(prep.prev_tick(b["t_us"].to_numpy(), b["lmid"].to_numpy(), np.array([open_t + 60 * US]))[0]))
        rows.append({"close": str(pd.Timestamp(close_t, unit="us")), "open": str(pd.Timestamp(open_t, unit="us")),
                     "hours": round((open_t - close_t) / 3.6e9, 2),
                     "friday_close": pd.Timestamp(int(close_t), unit="us").dayofweek == 4,
                     "cfd_gap_bp": (np.log(cfd_open) - np.log(cfd_close)) * 1e4,
                     "binance_move_bp": (np.log(bn_open) - np.log(bn_close)) * 1e4})
    df = pd.DataFrame(rows)
    if len(df):
        friday = df.pop("friday_close").to_numpy(bool)
        df["kind"] = np.where(friday & (df["hours"] > 24), "weekend",
                              np.where(df["hours"] < 2, "daily break", "collector outage/other"))
    return df


# --- order flow ---------------------------------------------------------------------------

def build_flow_frame(D):
    F = flow.base_frame(D["iv"], D["cfd"], D["bn"])
    g = F["g"].to_numpy()
    tr = D["trades"]
    F = pd.concat([F, ofi.trade_flow_windows(tr, g)], axis=1)
    ev = ofi.taker_events(tr)
    thr = ofi.expanding_day_threshold(ev, 0.99)
    F = pd.concat([F, ofi.event_flow_windows(ev, g, ev["size"].to_numpy() > thr, "large_net"),
                   ofi.event_flow_windows(ev, g, ev["levels"].to_numpy() >= 2, "sweep_net")], axis=1)
    bd = D.get("bookdepth")
    if bd is not None and len(bd):
        p = bd.pivot_table(index="t_us", columns="pct", values="depth")
        for band, name in ((0.2, "bd_imb_0p2"), (1.0, "bd_imb_1p0")):
            imb = (p[-band] - p[band]) / (p[-band] + p[band])
            F[name] = ofi.last_value(p.index.to_numpy() + US, imb.to_numpy(), g)   # 1 s publication allowance
    if "book_ticker" in D and len(D["book_ticker"]):
        bt = D["book_ticker"].sort_values(["t_us", "update_id"], kind="stable")
        e = bt["ofi"].to_numpy() if "ofi" in bt else ofi.cks_ofi(bt["bid_px"], bt["bid_qty"], bt["ask_px"], bt["ask_qty"])
        F = pd.concat([F, ofi.book_flow_features(bt["t_us"].to_numpy(), e, g, name="ofi_l1")], axis=1)
    if "l2" in D and len(D["l2"]):
        l2 = D["l2"].sort_values("t_us", kind="stable").reset_index(drop=True)
        if "mlofi" not in l2:                       # raw bn_book_l5 / bn_book_l2 rows
            l2 = ofi.l2_feature_frame(l2)
        lt = l2["t_us"].to_numpy()
        F = pd.concat([F, ofi.book_flow_features(lt, l2["mlofi"].to_numpy(), g, name="mlofi")], axis=1)
        for w in flow.WINDOWS_S:
            n = ofi._window_sum(lt, np.ones(len(lt)), g, w * US)
            for name in ("depth_imb", "micro_dev"):
                v = l2[name].to_numpy()
                s = ofi._window_sum(lt, v, g, w * US)
                F[f"{name}_{w}s"] = np.where(n > 0, s / np.maximum(n, 1), ofi.last_value(lt, v, g))
    return F


def run_flow(D, F, source):
    hyps = [h for h in HYPOTHESES if all(c in F.columns for c in h.columns())]
    pending = [h.key for h in HYPOTHESES if h not in hyps]
    rows = []
    for target_venue in ("cfd", "bn"):
        for h in hyps:
            for col in h.columns():
                for hz in flow.HORIZONS_S:
                    ctrl = flow.control_cols(h.controls if target_venue == "cfd" or h.family != "LL" else "bn")
                    if target_venue == "bn" and h.family == "LL":
                        continue          # Binance's own lagged return vs its own future: not a lead test
                    s = flow.score(F, col, f"{target_venue}_fwd_{hz}s", ctrl)
                    s.update(key=h.key, family=h.family, w=col, h_s=hz, target_venue=target_venue,
                             baseline=h.baseline)
                    if target_venue == "cfd":
                        s.update(flow.walk_forward(F, col, f"cfd_fwd_{hz}s", ctrl))
                    rows.append(s)
        log(f"flow scored on {target_venue}: {len(rows)} tests so far")
    R = pd.DataFrame(rows)
    cfd = R["target_venue"] == "cfd"
    pool = cfd & ~R["baseline"]
    R.loc[pool, "q_bh_all"] = flow.bh(R.loc[pool, "beta_p"])
    R.loc[pool, "p_holm_all"] = flow.holm(R.loc[pool, "beta_p"])
    for fam in R["family"].unique():
        m = pool & (R["family"] == fam)
        R.loc[m, "q_bh_family"] = flow.bh(R.loc[m, "beta_p"])
    # economics: best 2 CFD tests per family by incremental t (selection on the full sample,
    # trading evaluated walk-forward; flagged as such in the report)
    econ = []
    for fam, d in R[cfd].groupby("family"):
        for _, r in d.sort_values("beta_t", ascending=False).head(2).iterrows():
            ctrl = flow.control_cols(next(h.controls for h in HYPOTHESES if h.key == r["key"]))
            econ += flow.economics(F, r["w"], int(r["h_s"]), ctrl, D["cfd"])
    return R, pd.DataFrame(econ), pending


def run_live_extras(D, workers):
    """Live only: delay of the trade proxy vs the true L1 mid, and latency facts."""
    out = {"latency": D.get("latency"), "qdb_coverage": D.get("qdb_coverage")}
    p = D.get("bn_proxy")
    if p is not None and len(p) > 1000:
        bm = D["bn"]
        iv = prep.gaps_to_intervals(bm["t_us"].to_numpy(), D["t0"], D["t1"], 30 * US)
        lags = np.arange(-1000, 1001, 10) * 1000
        L, H, sxx, syy, _ = hy_pooled(bm["t_us"].to_numpy(), bm["lmid"].to_numpy(), p["t_us"].to_numpy(),
                                      p["lmid"].to_numpy(), iv, lags, workers)
        out["proxy_vs_l1"] = hy.summarize(L, H, sxx, syy, n_boot=300)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--source", choices=("archive", "questdb"), default="archive")
    ap.add_argument("--live-source", choices=("questdb", "fabric", "auto"), default=None,
                    help="where live/QuestDB/Kusto windows are read (research/common/fabric.py); "
                         "default: env AXIOMA_RESEARCH_SOURCE, else auto = Fabric for data older than 44 h")
    ap.add_argument("--broker", default="acgmarkets")
    ap.add_argument("--control-day", default="2026-11-20", help="day with both brokers in Kusto")
    ap.add_argument("--dup-policy", default="last", choices=("last", "first", "spread"))
    ap.add_argument("--n-boot", type=int, default=1000)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", default=None)
    ap.add_argument("--max-mem-gb", type=float, default=10.0,
                    help="address-space cap per process (this host is the production server)")
    ap.add_argument("--report-only", action="store_true",
                    help="rebuild report.md/PNGs from results.pkl of a previous run in --out")
    ap.add_argument("--skip", default="", help="comma list of steps to skip: xcorr,hy,vecm,events,flow,control,gaps")
    args = ap.parse_args(argv)
    if args.live_source:
        os.environ["AXIOMA_RESEARCH_SOURCE"] = args.live_source
    import resource
    cap = int(args.max_mem_gb * 2 ** 30)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))      # inherited by the HY worker processes
    out = pathlib.Path(args.out) if args.out else OUTPUT_DIR / ("live" if args.source == "questdb" else "")
    out.mkdir(parents=True, exist_ok=True)
    skip = set(filter(None, args.skip.split(",")))
    import pickle
    from . import report
    if args.report_only:
        report.write(pickle.loads((out / "results.pkl").read_bytes()), out)
        log(f"rebuilt {out / 'report.md'}")
        return

    log("loading data")
    D = load_data(args)
    R = {"args": vars(args), "bn_label": D["bn_label"], "missing_archive_days": D["missing"]}
    R["coverage"] = coverage_table(D)
    R["clock"] = prep.clock_diagnostics(D["raw"])
    R["n_intervals"] = len(D["iv"])
    R["cfd_spread_bp_median"] = float((D["cfd"]["spread"] / D["cfd"]["mid"]).median() * 1e4)
    R["cfd_spread_usd_median"] = float(D["cfd"]["spread"].median())
    log(f"joint hours {R['coverage']['joint_hours'].sum():.1f}")
    if "xcorr" not in skip:
        R["xcorr"] = run_xcorr(D, args.n_boot)
    if "hy" not in skip:
        R["hy"] = run_hy(D, args.n_boot, args.workers)
    if "vecm" not in skip:
        R["vecm"] = run_vecm(D)
    if "events" not in skip:
        R["events"] = run_events(D, args.n_boot)
        R["trade_events"] = run_large_trade_events(D, args.n_boot)
    if "control" not in skip:
        try:
            R["control"] = run_control(args, args.n_boot, args.workers)
        except Exception as e:          # Kusto outage: report the control as unavailable
            log(f"control failed: {e!r}"[:300])
            R["control"] = None
    if "gaps" not in skip:
        R["gaps"] = run_gaps(D)
    if "flow" not in skip:
        log("building 1 s decision frame")
        F = build_flow_frame(D)
        R["flow_rows"] = len(F)
        R["flow"], R["econ"], R["pending"] = run_flow(D, F, args.source)
        R["econ_ll"] = pd.DataFrame(flow.economics(F, "bn_ret_1s", 5, flow.control_cols("cfd"), D["cfd"])
                                    + flow.economics(F, "bn_ret_5s", 30, flow.control_cols("cfd"), D["cfd"]))
    if args.source == "questdb":
        R["live"] = run_live_extras(D, args.workers)
    (out / "results.pkl").write_bytes(pickle.dumps(R))
    report.write(R, out)
    log(f"wrote {out / 'report.md'}")


if __name__ == "__main__":
    main()
