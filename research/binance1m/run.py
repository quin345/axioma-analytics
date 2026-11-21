"""Binance XAUUSDT factors for the 1-minute XAUUSD CFD bot: build, screen, simulate, report.

    LEADLAG_CACHE=/root/axioma-analytics/research/leadlag/cache \
    LEADLAG_ENV_FILE=/root/axioma-analytics/.env \
    nice -n 10 venv/bin/python research/binance1m/run.py --source archive --broker acgmarkets \
        --start 2026-11-05 --end 2026-11-19

    ... --source questdb --broker icmarketssc --start 2026-11-21 --end 2026-12-05   # live tables

Read-only everywhere: metrics_1m (sqlite, mode=ro), Kusto, QuestDB (SELECT), public archives.
"""
import argparse
import json
import os
import pathlib
import resource
import sys
import time

import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance1m"

from leadlag import binance_archive as ba      # noqa: E402
from leadlag import ofi, prep                  # noqa: E402

from . import archive as bx                    # noqa: E402
from . import cfd as C                         # noqa: E402
from . import econ as E                        # noqa: E402
from . import factors as Fx                    # noqa: E402
from . import stats as S                       # noqa: E402
from .hypotheses import (B9_FILTERS, B10_DELAYS_S, BY_KEY, CONTROLS, HORIZONS,   # noqa: E402
                         PREREGISTERED_ON, VOL_CONTROLS, scored)

US = prep.US
DAY_US = prep.DAY_US
RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[1]

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# --- Binance data per source ------------------------------------------------------------------

def archive_days(start, end):
    """Yields (day, dict of Binance inputs for bars in that day) using day d-1..d+1 of trades."""
    days = pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="D")
    cache = {}

    def trades(d):
        k = d.date().isoformat()
        if k not in cache:
            try:
                cache[k] = ba.load_aggtrades_day(d)
            except ba.ArchiveMissing:
                cache[k] = None
        return cache[k]

    for d in days:
        prev, cur, nxt = trades(d - pd.Timedelta(days=1)), trades(d), trades(d + pd.Timedelta(days=1))
        for k in list(cache):
            if pd.Timestamp(k) < d - pd.Timedelta(days=1):
                del cache[k]
        if cur is None:
            yield d, None
            continue
        tr = pd.concat([x for x in (prev, cur, nxt) if x is not None], ignore_index=True)
        ev = ofi.taker_events(tr)
        d0 = d.value // 1000
        ev_prev = ev[(ev["t_us"] >= d0 - DAY_US) & (ev["t_us"] < d0)]
        thr, thr_val = Fx.size_thresholds(ev, ev_prev)
        try:
            bd = pd.concat([ba.load_bookdepth_day(x) for x in (d - pd.Timedelta(days=1), d)], ignore_index=True)
        except ba.ArchiveMissing:
            bd = None
        yield d, {"trades": tr, "events": ev, "size_thr": thr, "size_thr_value": thr_val,
                  "bn_mid": prep.binance_touch_mid(tr), "depth": Fx.depth_wide(bd)}


def premium_archive(start, end):
    kl, miss = bx.load_range(bx.load_klines_day, pd.Timestamp(start) - pd.Timedelta(days=2), end,
                             "premiumIndexKlines")
    return kl, miss


def metrics_archive(start, end):
    return bx.load_range(bx.load_metrics_day, pd.Timestamp(start) - pd.Timedelta(days=1), end)


def questdb_inputs(start, end):
    from leadlag import questdb as Q
    a, b = pd.Timestamp(start) - pd.Timedelta(minutes=10), pd.Timestamp(end) + pd.Timedelta(days=1)
    tr = Q.load_aggtrades(a, b)
    bt = Q.load_book_ticker_compact(a, b)
    l2 = Q.load_l2_features(a, b)
    mp = Q.load("bn_mark_price", a - pd.Timedelta(days=1), b)
    prem = None
    if len(mp):
        mp = mp.sort_values("t_us")
        x = pd.DataFrame({"t_us": mp["t_us"].to_numpy(),
                          "p": ((mp["mark_px"] - mp["index_px"]) / mp["index_px"]).to_numpy(float)})
        x["m"] = x["t_us"] // (60 * US)
        last = x.groupby("m").last()
        prem = pd.DataFrame({"close_us": (last.index.to_numpy() + 1) * 60 * US - 1000, "close": last["p"].to_numpy()})
    ev = ofi.taker_events(tr) if len(tr) else None
    return {"trades": tr if len(tr) else None, "events": ev,
            "size_thr": np.full(len(ev), np.quantile(ev["size"], 0.99)) if ev is not None and len(ev) > 100 else None,
            "bn_mid": prep.bookticker_mid(bt) if len(bt) else None, "l2": l2, "premium": prem,
            "coverage": Q.coverage(), "latency": {"agg_trade": Q.latency_diagnostics(tr)}}


# --- assembly ----------------------------------------------------------------------------------------

def build(args):
    t0 = pd.Timestamp(args.start).value // 1000
    t1 = (pd.Timestamp(args.end) + pd.Timedelta(days=1)).value // 1000
    bars = C.load_bars(args.db, args.broker, args.start, args.end)
    log(f"bars: {len(bars)} rows, {int(bars['has_data'].sum())} with data")
    ticks_df = C.load_ticks(args.broker, args.start, args.end)
    ticks = C.Ticks(ticks_df)
    log(f"CFD ticks: {len(ticks_df)}")
    lags = sorted(set([args.lag_ms] + list(args.lag_sens_ms)))
    entry_us = int(args.entry_s * US)
    meta = {"missing": {}}
    parts = {L: [] for L in lags}
    bn_t = []
    T_all = bars["T"].to_numpy()
    if args.source == "archive":
        prem, meta["missing"]["premiumIndexKlines"] = premium_archive(args.start, args.end)
        met, meta["missing"]["metrics"] = metrics_archive(args.start, args.end)
        meta["size_thr"] = {}
        for d, X in archive_days(args.start, args.end):
            d0 = d.value // 1000
            sel = (T_all >= d0) & (T_all < d0 + DAY_US)
            if X is None:
                meta["missing"].setdefault("aggTrades", []).append(d.date().isoformat())
                continue
            meta["size_thr"][d.date().isoformat()] = X["size_thr_value"]
            bn_t.append(X["bn_mid"]["t_us"].to_numpy()[(X["bn_mid"]["t_us"] >= d0) & (X["bn_mid"]["t_us"] < d0 + DAY_US)])
            for L in lags:
                parts[L].append(Fx.point_factors(T_all[sel], L * 1000, entry_us, X["bn_mid"], X["trades"],
                                                 X["events"], X["size_thr"], depth=X["depth"], premium=prem,
                                                 metrics=met, cfd=ticks, metrics_lag_us=args.metrics_lag_s * US))
                if L == args.lag_ms and args.metrics_lag_s != 300:
                    alt = Fx.oi_signal(met, X["bn_mid"]["t_us"].to_numpy(), X["bn_mid"]["lmid"].to_numpy(),
                                       T_all[sel] - L * 1000, 300 * US)
                    parts[L][-1]["oi_flow_lag300"] = alt["oi_flow"]
            log(f"factors {d.date()}: {int(sel.sum())} bars")
        try:
            fd = bx.load_funding(pd.Timestamp(args.start), pd.Timestamp(args.end) + pd.Timedelta(days=1))
            meta["funding"] = {"prints": len(fd), "mean_rate": float(fd["rate"].mean()) if len(fd) else None,
                               "min_rate": float(fd["rate"].min()) if len(fd) else None,
                               "max_rate": float(fd["rate"].max()) if len(fd) else None,
                               "interval_h": float(np.median(np.diff(fd["t_us"])) / 3.6e9) if len(fd) > 1 else None}
        except Exception as e:      # REST is optional (descriptive only)
            meta["funding"] = {"error": str(e)[:200]}
    else:
        X = questdb_inputs(args.start, args.end)
        meta["questdb"] = {"coverage": X["coverage"], "latency": X["latency"]}
        if X["bn_mid"] is None:
            raise SystemExit("QuestDB has no bn_book_ticker rows in the range")
        bn_t.append(X["bn_mid"]["t_us"].to_numpy())
        for L in lags:
            parts[L].append(Fx.point_factors(T_all, L * 1000, entry_us, X["bn_mid"], X["trades"], X["events"],
                                             X["size_thr"], l2=X["l2"], premium=X["premium"], cfd=ticks))
    bn_t = np.sort(np.concatenate(bn_t)) if bn_t else np.empty(0, "int64")
    iv = prep.joint_intervals(ticks.t, bn_t, t0, t1)
    meta["joint_hours"] = float(((iv[:, 1] - iv[:, 0]).sum()) / 3.6e9) if len(iv) else 0.0
    frames = {}
    tg = E.targets(T_all, ticks, iv, entry_us)
    base_cols = ["T", "slot_end", "has_data", "in_range", "z_poc", "bot_side", "poc_dist_60", "range_pos_12",
                 "events_z", "cfd_ret_1", "cfd_ret_3", "realised_vol_pct", "sigma_bar", "spread_med_60",
                 "spread_median", "mid_close"]
    for L in lags:
        f = pd.concat(parts[L], ignore_index=True) if parts[L] else pd.DataFrame({"T": []})
        F = bars[base_cols].merge(f, on="T", how="left")
        F = pd.concat([F, tg], axis=1)
        valid = F["has_data"].astype(bool) & (ticks.age(F["T"].to_numpy()) <= 30) & \
            (F["bn_age_s"].fillna(np.inf) <= 30) & prep.in_intervals(F["T"].to_numpy() - 60 * US, iv)
        fcols = [c for c in f.columns if c != "T"]
        F.loc[~valid, fcols] = np.nan
        F["valid"] = valid
        frames[L] = Fx.finalise(F)
    log(f"joint session hours: {meta['joint_hours']:.1f}; valid bars {int(frames[args.lag_ms]['valid'].sum())}")
    return frames, ticks, iv, meta


# --- analysis -----------------------------------------------------------------------------------------

def screen(F, disc, hold, source):
    rows = []
    for h, col in scored(source):
        if col not in F:
            continue
        for k in HORIZONS:
            tg = [(f"absy_{k}", VOL_CONTROLS), (f"rv_{k}", VOL_CONTROLS)] if h.target == "vol" \
                else [(f"y_{k}", CONTROLS)]
            for tgt, ctr in tg:
                r = S.ic_test(F[disc], col, tgt, ctr)
                rows.append({"hyp": h.key, "factor": col, "h": k, "target": tgt, **r})
    T = pd.DataFrame(rows)
    if T.empty:
        return T, T
    T["q"] = S.bh(T["pic_p"].to_numpy())
    picks = []
    for key, g in T.groupby("hyp", sort=False):
        g = g.dropna(subset=["pic_t"])
        if g.empty:
            continue
        best = g.sort_values("pic_t", ascending=False).iloc[0]
        eligible = bool(best["q"] <= 0.10 and best["pic_t"] > 0 and best["sign_consistent"])
        picks.append({**best.to_dict(), "eligible": eligible})
    P = pd.DataFrame(picks)
    n = max(1, int(P["eligible"].sum())) if len(P) else 1
    out = []
    for _, p in P.iterrows():
        ctr = VOL_CONTROLS if BY_KEY[p["hyp"]].target == "vol" else CONTROLS
        r = S.ic_test(F[hold], p["factor"], p["target"], ctr)
        hd = S.hac_test(F[disc], p["factor"], p["target"], ctr, int(p["h"]))
        hh = S.hac_test(F[hold], p["factor"], p["target"], ctr, int(p["h"]))
        wf = S.walk_forward(F, p["factor"], p["target"], ctr)
        verdict = "not picked"
        if p["eligible"]:
            verdict = "confirmed" if (np.isfinite(r.get("pic_p", np.nan)) and r["pic_p"] < 0.05 / n) else \
                ("right sign, not significant" if r.get("pic", np.nan) > 0 else "failed")
        out.append({"hyp": p["hyp"], "factor": p["factor"], "h": int(p["h"]), "target": p["target"],
                    "disc_ic": p["ic"], "disc_pic": p["pic"], "disc_pic_t": p["pic_t"], "disc_q": p["q"],
                    "disc_sign_consistent": p["sign_consistent"], "eligible": p["eligible"],
                    "hold_ic": r.get("ic"), "hold_pic": r.get("pic"), "hold_pic_t": r.get("pic_t"),
                    "hold_pic_p": r.get("pic_p"), "bonferroni_alpha": 0.05 / n, "verdict": verdict,
                    "disc_beta": hd["beta"], "disc_beta_t": hd["beta_t"], "hold_beta": hh["beta"],
                    "hold_beta_t": hh["beta_t"], **wf})
    return T, pd.DataFrame(out)


def factor_econ(F, picks, hold, ticks, iv, entry_us):
    rows = []
    H = F[hold]
    for _, p in picks.iterrows():
        if not p["target"].startswith("y_"):
            continue
        z = Fx._rolling_z(F[p["factor"]], Fx.ZW)[hold].to_numpy()
        tr = E.factor_strategy(H["T"].to_numpy(), z, ticks, iv, entry_us, int(p["h"]))
        s = E.summarize(tr)
        rows.append({"hyp": p["hyp"], "factor": p["factor"], "h": int(p["h"]), **s,
                     "gross_bp": float(tr["gross_bp"].mean()) if len(tr) else np.nan})
    return pd.DataFrame(rows)


def vol_compare(F, hold):
    """B8 head to head on holdout: partial IC of each activity measure vs |y_h|, controlling realised vol."""
    rows = []
    for col in ("bn_act_vol_z", "bn_act_cnt_z", "events_z"):
        for k in HORIZONS:
            for tgt in (f"absy_{k}", f"rv_{k}"):
                r = S.ic_test(F[hold], col, tgt, ("realised_vol_pct",))
                rows.append({"measure": col, "h": k, "target": tgt, "pic": r.get("pic"), "pic_t": r.get("pic_t"),
                             "ic": r.get("ic")})
            if col != "events_z":
                r = S.ic_test(F[hold], col, f"rv_{k}", ("realised_vol_pct", "events_z"))
                rows.append({"measure": col + " | events_z", "h": k, "target": f"rv_{k}", "pic": r.get("pic"),
                             "pic_t": r.get("pic_t"), "ic": r.get("ic")})
    return pd.DataFrame(rows)


def b9(F, ticks, iv, entry_us, cut, end_T):
    """Baseline bot vs Binance-agreement filters, holdout only (trades entered after the cut)."""
    rows, trades = [], {}
    for roll in (True, False):
        tag = "rollover" if roll else "one-bar"
        base = E.simulate_bot(F, ticks, iv, entry_us, rollover=roll, start_T=cut, end_T=end_T)
        trades[f"base_{tag}"] = base
        rows.append({"variant": tag, "filter": "baseline", **E.summarize(base)})
        idx = pd.Series(np.arange(len(F)), index=F["T"].to_numpy())
        for name, col in B9_FILTERS:
            f = F[col].to_numpy()
            side = F["bot_side"].to_numpy()
            agree = np.sign(f) == side
            if len(base):
                fb = f[idx.reindex(base["entry_T"]).to_numpy()]
                a = np.sign(fb) == base["side"].to_numpy()
                d = np.sign(fb) == -base["side"].to_numpy()
                t, p = S.welch(base["pnl_bp"][a], base["pnl_bp"][d])
                rows.append({"variant": tag, "filter": f"{name} {col}: baseline trades AGREE",
                             **E.summarize(base[a]), "welch_t_vs_disagree": t, "welch_p": p})
                rows.append({"variant": tag, "filter": f"{name} {col}: baseline trades DISAGREE",
                             **E.summarize(base[d])})
            for lab, allow in (("enter only if agree", agree), ("enter only if not agree", ~agree)):
                tr = E.simulate_bot(F, ticks, iv, entry_us, allow=allow, rollover=roll, start_T=cut, end_T=end_T)
                trades[f"{name}_{lab}_{tag}"] = tr
                rows.append({"variant": tag, "filter": f"{name} {col}: {lab}", **E.summarize(tr)})
    return pd.DataFrame(rows), trades


def b10(F, ticks, entry_us, hold, lag_ms):
    H = F[hold & (F["bot_side"] != 0) & F["valid"]].copy()
    g = E.delay_gain(H["T"].to_numpy(), H["bot_side"].to_numpy(), ticks, entry_us, B10_DELAYS_S)
    H = pd.concat([H.reset_index(drop=True), g], axis=1)
    rows = []
    for xc in ("x_1s", "x_2s", "x_entry"):
        H[f"neg_{xc}"] = -H["bot_side"] * H[xc]
        for D in B10_DELAYS_S:
            r = S.ic_test(H, f"neg_{xc}", f"imp_{D}s", ())
            m = H[f"neg_{xc}"] > 0              # Binance moved against the trade: delay
            imp = H[f"imp_{D}s"]
            rows.append({"window": xc, "delay_s": D, "n": int(imp.notna().sum()), "ic": r.get("ic"),
                         "ic_t": r.get("ic_t"), "mean_imp_all_bp": float(imp.mean()),
                         "mean_imp_if_rule_bp": float(imp[m].mean()), "n_rule": int(m.sum()),
                         "mean_imp_else_bp": float(imp[~m].mean())})
    return pd.DataFrame(rows)


def lag_sensitivity(frames, picks, disc, hold):
    rows = []
    for L, F in frames.items():
        for _, p in picks.iterrows():
            ctr = CONTROLS if p["target"].startswith("y_") else VOL_CONTROLS
            r = S.ic_test(F[hold], p["factor"], p["target"], ctr)
            rows.append({"lag_ms": L, "hyp": p["hyp"], "factor": p["factor"], "h": p["h"],
                         "hold_pic": r.get("pic"), "hold_pic_t": r.get("pic_t")})
    return pd.DataFrame(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", choices=("archive", "questdb"), default="archive")
    ap.add_argument("--live-source", choices=("questdb", "fabric", "auto"), default=None,
                    help="where live/QuestDB/Kusto windows are read (research/common/fabric.py); "
                         "default: env AXIOMA_RESEARCH_SOURCE, else auto = Fabric for data older than 20 h")
    ap.add_argument("--broker", choices=sorted(C.STREAMS), default="acgmarkets")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--lag-ms", type=int, default=250)
    ap.add_argument("--lag-sens-ms", type=int, nargs="*", default=[1000, 2000])
    ap.add_argument("--entry-s", type=float, default=2.75)
    ap.add_argument("--entry-sens-s", type=float, nargs="*", default=[2.0, 3.5])
    ap.add_argument("--metrics-lag-s", type=int, default=360)
    ap.add_argument("--db", default=None, help="axioma.db (default: pipeline config db_path)")
    ap.add_argument("--out", default=str(RESEARCH_DIR / "output" / "binance1m"))
    ap.add_argument("--max-mem-gb", type=float, default=8.0)
    args = ap.parse_args(argv)
    if args.live_source:
        os.environ["AXIOMA_RESEARCH_SOURCE"] = args.live_source
    cap = int(args.max_mem_gb * 2 ** 30)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    if args.db is None:
        sys.path.insert(0, str(RESEARCH_DIR))
        import config as rconfig        # research/config.py
        args.db = str(rconfig.db_path())
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log(f"pre-registration {PREREGISTERED_ON}; source {args.source}; broker {args.broker}; {args.start}..{args.end}")

    frames, ticks, iv, meta = build(args)
    F = frames[args.lag_ms]
    F = F[F["in_range"].astype(bool)].reset_index(drop=True)
    for L in frames:
        frames[L] = frames[L][frames[L]["in_range"].astype(bool)].reset_index(drop=True)
    entry_us = int(args.entry_s * US)
    res = {"args": {k: v for k, v in vars(args).items() if k != "db"}, "meta": meta,
           "preregistered_on": PREREGISTERED_ON}
    ndays = F.loc[F["valid"], "T"].floordiv(DAY_US).nunique()
    res["valid_bars"], res["valid_days"] = int(F["valid"].sum()), int(ndays)
    cov = F.groupby(F["T"] // DAY_US).agg(bars=("T", "size"), with_data=("has_data", "sum"),
                                          valid=("valid", "sum"), signals=("bot_side", lambda s: int((s != 0).sum())))
    cov.index = pd.to_datetime(cov.index * DAY_US, unit="us").date
    cov.to_csv(out / "coverage.csv")
    F.to_parquet(out / "frame.parquet", index=False)
    if res["valid_bars"] < 300:
        log("too few valid bars for the screen; frame written, stopping")
        res["status"] = "insufficient data"
        (out / "results.json").write_text(json.dumps(res, indent=1, default=str))
        from . import report
        report.write(out, res, F, {})
        return 0
    disc, hold, cut = S.split(F)
    res["split"] = {"cut": str(pd.Timestamp(cut, unit="us", tz="UTC")), "disc_bars": int((disc & F["valid"]).sum()),
                    "hold_bars": int((hold & F["valid"]).sum())}
    log(f"split at {res['split']['cut']}")
    table, picks = screen(F, disc, hold, args.source)
    table.to_csv(out / "screen_discovery.csv", index=False)
    picks.to_csv(out / "picks_holdout.csv", index=False)
    log("screen done")
    econ = factor_econ(F, picks, hold, ticks, iv, entry_us)
    econ.to_csv(out / "factor_econ.csv", index=False)
    vc = vol_compare(F, hold)
    vc.to_csv(out / "b8_vol_compare.csv", index=False)
    end_T = int(F["T"].max()) + 60 * US
    b9t, b9trades = b9(F, ticks, iv, entry_us, cut, end_T)
    b9t.to_csv(out / "b9_filter.csv", index=False)
    for k, v in b9trades.items():
        if k.startswith("base_"):
            v.to_csv(out / f"b9_trades_{k}.csv", index=False)
    # sensitivity: entry time for baseline and the primary filter
    sens = []
    for es in [args.entry_s] + list(args.entry_sens_s):
        eu = int(es * US)
        base = E.simulate_bot(F, ticks, iv, eu, start_T=cut, end_T=end_T)
        sens.append({"entry_s": es, "filter": "baseline", **E.summarize(base)})
        allow = np.sign(F["tfi_vol_60s"].to_numpy()) == F["bot_side"].to_numpy()
        tr = E.simulate_bot(F, ticks, iv, eu, allow=allow, start_T=cut, end_T=end_T)
        sens.append({"entry_s": es, "filter": "B9a agree", **E.summarize(tr)})
        nost = E.simulate_bot(F, ticks, iv, eu, stops=False, start_T=cut, end_T=end_T)
        sens.append({"entry_s": es, "filter": "baseline, no stops", **E.summarize(nost)})
    pd.DataFrame(sens).to_csv(out / "b9_entry_sensitivity.csv", index=False)
    # full-sample baseline for context (discovery + holdout)
    full = E.simulate_bot(F, ticks, iv, entry_us, end_T=end_T)
    res["baseline_full_sample"] = E.summarize(full)
    b10t = b10(F, ticks, entry_us, hold, args.lag_ms)
    b10t.to_csv(out / "b10_entry_timing.csv", index=False)
    ls = lag_sensitivity(frames, picks, disc, hold)
    if "oi_flow_lag300" in F:
        r = S.ic_test(F[hold], "oi_flow_lag300", "y_1", CONTROLS)
        res["b7_metrics_lag300_hold_y1"] = r
    ls.to_csv(out / "lag_sensitivity.csv", index=False)
    log("economics done")
    from . import report
    report.write(out, res, F, {"screen": table, "picks": picks, "econ": econ, "vol": vc, "b9": b9t,
                               "b9_sens": pd.DataFrame(sens), "b10": b10t, "lag": ls, "coverage": cov,
                               "b9_trades": b9trades, "disc": disc, "hold": hold})
    (out / "results.json").write_text(json.dumps(res, indent=1, default=str))
    log(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
