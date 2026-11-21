"""Binance features per 1-minute bucket (families F1-F9), from Binance data only.

Every column f[m] uses buckets <= m (rolling windows end at m) or time-stamped rows available at
A(m) = (m + 1) * 60 s + 1.75 s (= decision time T + 2 s - 250 ms). A feature at bar close T is
f[T / 60 s - 1]. Columns that also need the target ("own") price (div_*, basis_*, idxgap_*) are
added in panel.py. Orientation: + predicts a higher target (registry.py).
"""
import datetime as dt
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

US = 1_000_000
MIN_US = 60 * US
A_OFFSET_US = 2 * US - 250_000          # A = T + 1.75 s
METRICS_WINDOW_US = 5 * MIN_US           # a metrics row stamped X describes [X, X + 5 min)
METRICS_PAD_US = 60 * US                 # publication margin after the window closes
NY = ZoneInfo("America/New_York")
LON = ZoneInfo("Europe/London")
FOMC_2025_2027 = ("2025-12-10", "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29",
                  "2026-09-16", "2026-10-28", "2026-12-09", "2027-01-27")


def rz(x, w, minp=None):
    """Rolling z over the trailing w buckets (including the current one)."""
    s = pd.Series(np.asarray(x, float))
    r = s.rolling(w, min_periods=minp or max(2, w // 4))
    sd = r.std()
    return ((s - r.mean()) / sd.where(sd > 0)).to_numpy()


def rsum(x, w):
    return pd.Series(np.asarray(x, float)).rolling(w, min_periods=w).sum().to_numpy()


def lret(c, w):
    lc = np.log(np.asarray(c, float))
    out = np.full(len(lc), np.nan)
    out[w:] = (lc[w:] - lc[:-w]) * 1e4
    return out


def ffill(x, limit=None):
    return pd.Series(np.asarray(x, float)).ffill(limit=limit).to_numpy()


def asof(t_rows, v_rows, A, max_age_us):
    """Value of the last row with t_rows <= A (t_rows sorted), NaN if older than max_age."""
    t_rows = np.asarray(t_rows, "int64")
    k = np.searchsorted(t_rows, A, side="right") - 1
    ok = k >= 0
    kk = np.clip(k, 0, None)
    ok &= (A - t_rows[kk]) <= max_age_us
    v = np.asarray(v_rows, float)
    return np.where(ok, v[kk] if len(v) else np.nan, np.nan)


def decision_A(m):
    return (np.asarray(m, "int64") + 1) * MIN_US + A_OFFSET_US


# --- per family ---------------------------------------------------------------------------------

def price_flow(k):
    """F1/F2/F8 from XAUUSDT klines grid k (close, volume, taker_buy_volume, count)."""
    c = ffill(k["close"].to_numpy(), limit=5)
    v = k["volume"].fillna(0).to_numpy(float)
    tb = k["taker_buy_volume"].fillna(0).to_numpy(float)
    n = k["count"].fillna(0).to_numpy(float)
    sv = 2 * tb - v
    r1 = lret(c, 1)
    out = {"bn_close": c}
    for w in (1, 5, 15, 60, 240):
        out[f"bn_ret_{w}m"] = lret(c, w)
    for w in (1, 5, 15, 60):
        V = rsum(v, w)
        out[f"tfi_vol_{w}m"] = np.divide(rsum(sv, w), V, out=np.zeros(len(v)), where=V > 0)
    for w in (1, 5):
        out[f"sflow_z_{w}m"] = rz(rsum(sv, w), 1440, 240)
    for w in (30, 60):
        V = rsum(v, w)
        out[f"vpin_{w}m"] = np.divide(rsum(np.abs(sv), w), V, out=np.full(len(v), np.nan), where=V > 0)
    # Kyle lambda: rolling 60-bucket slope of the 1-minute return on standardised signed volume
    s = pd.Series(sv)
    svz = (s / s.rolling(1440, min_periods=240).std()).to_numpy()
    R, S = pd.Series(r1), pd.Series(svz)
    cov = (R * S).rolling(60, min_periods=30).mean() - R.rolling(60, min_periods=30).mean() * S.rolling(60, min_periods=30).mean()
    var = S.rolling(60, min_periods=30).var(ddof=0)
    out["kyle_60m"] = (cov / var.where(var > 0)).abs().to_numpy()
    for w in (5, 15):
        out[f"absorb_{w}m"] = rz(out[f"tfi_vol_{w}m"], 1440, 240) - rz(out[f"bn_ret_{w}m"], 1440, 240)
    out["bn_act_vol_z"] = rz(np.log1p(v), 60, 15)
    out["bn_act_cnt_z"] = rz(np.log1p(n), 60, 15)
    out["bn_act_vol5_z"] = rz(np.log1p(rsum(v, 5)), 60, 15)
    r1sq = np.nan_to_num(r1) ** 2
    for w in (15, 60, 240):
        out[f"bn_rv_{w}m"] = np.sqrt(rsum(r1sq, w))
    out["bn_rv_ratio"] = out["bn_rv_15m"] / out["bn_rv_240m"] * np.sqrt(240 / 15)
    # liquidation-like: a 1-minute move > 4 rolling sd in the last 5 buckets (OI condition in metrics_features)
    sd = pd.Series(r1).rolling(240, min_periods=60).std().shift(1).to_numpy()
    big = pd.Series(np.abs(r1) > 4 * sd).astype(float).rolling(5, min_periods=1).max().to_numpy() > 0
    out["_liq_move"] = big
    out["ev_bn_act_z"] = rz(np.log1p(rsum(v, 15)), 1440, 240)
    del out["bn_rv_240m"]
    return out


def micro(f, v_total):
    """F2 from aggTrades micro-aggregates (flow grid f)."""
    out = {}
    nb, ns = f["n_buy"].fillna(0).to_numpy(float), f["n_sell"].fillna(0).to_numpy(float)
    eb, es = f["ev_buy_n"].fillna(0).to_numpy(float), f["ev_sell_n"].fillna(0).to_numpy(float)
    sb, ss = f["ev_buy_size"].fillna(0).to_numpy(float), f["ev_sell_size"].fillna(0).to_numpy(float)
    big, sw = f["big_signed"].fillna(0).to_numpy(float), f["sweep_signed"].fillna(0).to_numpy(float)
    q = f["qty"].fillna(0).to_numpy(float)
    have = f["n_buy"].notna().to_numpy()
    for w in (1, 5, 15):
        N = rsum(nb + ns, w)
        out[f"tfi_cnt_{w}m"] = np.divide(rsum(nb - ns, w), N, out=np.zeros(len(nb)), where=N > 0)
        Q = rsum(q, w)
        out[f"big_{w}m"] = np.divide(rsum(big, w), Q, out=np.zeros(len(nb)), where=Q > 0)
    for w in (1, 5):
        E = rsum(eb + es, w)
        out[f"sweep_{w}m"] = np.divide(rsum(sw, w), E, out=np.zeros(len(nb)), where=E > 0)
    for w in (5, 15):
        mb = np.divide(rsum(sb, w), rsum(eb, w), out=np.full(len(nb), np.nan), where=rsum(eb, w) > 0)
        ms = np.divide(rsum(ss, w), rsum(es, w), out=np.full(len(nb), np.nan), where=rsum(es, w) > 0)
        out[f"sizeskew_{w}m"] = np.log(mb / ms)
    have_w = pd.Series(have.astype(float)).rolling(15, min_periods=1).min().to_numpy() > 0
    for k in list(out):
        out[k] = np.where(have_w, out[k], np.nan)
    return out


def premium_funding(m, prem, funding):
    """F4. prem: premiumIndexKlines grid (close = premium fraction). funding: t_us, rate."""
    p = ffill(prem["close"].to_numpy(float), limit=5)
    out = {}
    mean60 = pd.Series(p).rolling(60, min_periods=30).mean()
    out["neg_prem_z"] = -((mean60 - mean60.rolling(1440, min_periods=360).mean())
                          / mean60.rolling(1440, min_periods=360).std()).to_numpy()
    out["neg_prem_bp"] = -p * 1e4
    for w in (5, 15, 60):
        d = np.full(len(p), np.nan)
        d[w:] = (p[w:] - p[:-w]) * 1e4
        out[f"dprem_{w}m"] = d
    A = decision_A(m)
    if funding is not None and len(funding):
        ft = funding["t_us"].to_numpy("int64")
        out["neg_funding"] = -asof(ft, funding["rate"].to_numpy(float), A, 9 * 3600 * US) * 1e4
        # predicted funding: mean premium of the buckets since the last print (buckets ending <= A)
        k = np.searchsorted(ft, A, side="right") - 1
        last = np.where(k >= 0, ft[np.clip(k, 0, None)], -1)
        m_last = last // MIN_US                       # first bucket after the print starts here
        cs = np.r_[0.0, np.cumsum(np.nan_to_num(p))]
        cn = np.r_[0.0, np.cumsum(np.isfinite(p))]
        i1 = np.arange(len(m)) + 1
        i0 = np.clip(np.searchsorted(m, m_last, side="left"), 0, len(m))
        cnt = cn[i1] - cn[i0]
        out["neg_pred_funding"] = np.where((k >= 0) & (cnt > 0), -(cs[i1] - cs[i0]) / np.maximum(cnt, 1) * 1e4, np.nan)
    else:
        out["neg_funding"] = out["neg_pred_funding"] = np.full(len(m), np.nan)
    return out


def metrics_features(m, met, bn_close, liq_move):
    """F5 from 5-minute metrics rows, usable at create_time + 5 min + 60 s <= A, max age 10 min."""
    A = decision_A(m)
    nanv = np.full(len(m), np.nan)
    names = ["oi_flow_5m", "oi_flow_15m", "oi_flow_60m", "top_ls_d60", "neg_retail_ls_z", "taker_ls_z",
             "liq_rev", "doi_abs_z"]
    if met is None or len(met) == 0:
        return {k: nanv.copy() for k in names}
    met = met.sort_values("t_us").drop_duplicates("t_us").reset_index(drop=True)
    t = met["t_us"].to_numpy("int64")
    # put metrics rows on a regular 5-minute grid so row lags are time lags
    g = pd.DataFrame({"t_us": np.arange(t[0], t[-1] + 1, 5 * MIN_US, dtype="int64")})
    g = g.merge(met, on="t_us", how="left")
    tg = g["t_us"].to_numpy()
    loi = np.log(g["oi"].to_numpy(float))
    # Binance perp close at the metrics stamp (bucket ending at the stamp)
    mb = tg // MIN_US - 1
    pos = np.searchsorted(m, mb)
    okp = (pos < len(m)) & (m[np.clip(pos, 0, len(m) - 1)] == mb)
    lc = np.where(okp, np.log(np.asarray(bn_close, float)[np.clip(pos, 0, len(m) - 1)]), np.nan)
    rows = {}
    for w in (5, 15, 60):
        k = w // 5
        d = np.full(len(g), np.nan)
        d[k:] = loi[k:] - loi[:-k]
        r = np.full(len(g), np.nan)
        r[k:] = lc[k:] - lc[:-k]
        rows[f"oi_flow_{w}m"] = rz(d, 288, 72) * np.sign(r)
        if w == 5:
            rows["doi_abs_z"] = rz(np.abs(d), 288, 72)
            rows["_oi_drop"] = (d < 0).astype(float)
            rows["_oi_drop"][~np.isfinite(d)] = np.nan
    lt = np.log(g["top_ls_sum"].to_numpy(float))
    d12 = np.full(len(g), np.nan)
    d12[12:] = lt[12:] - lt[:-12]
    rows["top_ls_d60"] = rz(d12, 288, 72)
    rows["neg_retail_ls_z"] = -rz(np.log(g["ls_count"].to_numpy(float)), 288, 72)
    rows["taker_ls_z"] = rz(np.log(g["taker_ls_vol"].to_numpy(float)), 288, 72)
    # create_time is the START of the 5-minute window the row describes (taker ratio over
    # [X, X + 5 min) correlates 0.975 with klines over that window, 0.22 with [X - 5, X); OI deltas
    # track volume in [X, X + 5 min)): usable at X + 5 min + METRICS_PAD.
    avail = tg + METRICS_WINDOW_US + METRICS_PAD_US
    out = {k: asof(avail, v, A, 10 * MIN_US) for k, v in rows.items()}
    drop = out.pop("_oi_drop")
    r5 = lret(bn_close, 5)
    out["liq_rev"] = np.where(np.isfinite(drop), np.where(liq_move & (drop > 0), -np.sign(r5), 0.0), np.nan)
    return out


def depth_features(m, bd):
    """F3 from archived bookDepth: snapshot usable at stamp + 1 s <= A, age <= 120 s."""
    nanv = np.full(len(m), np.nan)
    names = ["depth_imb_0p2", "depth_imb_1", "depth_imb_2", "ddepth_5m", "ddepth_15m", "neg_depth_z"]
    if bd is None or len(bd) == 0:
        return {k: nanv.copy() for k in names}
    w = bd.pivot_table(index="t_us", columns="pct", values="depth", aggfunc="last").sort_index()
    t = w.index.to_numpy("int64") + US
    A = decision_A(m)
    out = {}
    for p, nm in ((0.2, "0p2"), (1.0, "1"), (2.0, "2")):
        b = w[-p].to_numpy(float) if -p in w else np.full(len(w), np.nan)
        a = w[p].to_numpy(float) if p in w else np.full(len(w), np.nan)
        out[f"depth_imb_{nm}"] = asof(t, (b - a) / (b + a), A, 120 * US)
        if nm == "1":
            lr = np.log(b) - np.log(a)
            tot = np.log(b + a)
    x = asof(t, lr, A, 120 * US)
    for k in (5, 15):
        out[f"ddepth_{k}m"] = x - asof(t, lr, A - k * MIN_US, 120 * US)
    out["neg_depth_z"] = -rz(asof(t, tot, A, 120 * US), 1440, 240)
    return out


def cross_asset(m, closes, xau_close):
    """F6. closes: dict sym -> close array on the grid."""
    out = {}
    for sym, tag in (("XAGUSDT", "xag"), ("XPTUSDT", "xpt"), ("BTCUSDT", "btc"), ("SPYUSDT", "spy"),
                     ("QQQUSDT", "qqq"), ("CLUSDT", "cl")):
        c = ffill(closes[sym], limit=5)
        for w in (5, 15, 60):
            out[f"{tag}_ret_{w}m"] = lret(c, w)
        if tag in ("btc", "xag"):
            r1 = np.nan_to_num(lret(c, 1)) ** 2
            out[f"{tag}_rv_z"] = rz(np.sqrt(rsum(r1, 60)), 1440, 240)
    lx = np.log(ffill(xau_close, limit=5))
    out["neg_gsr_z"] = -rz(lx - np.log(ffill(closes["XAGUSDT"], limit=5)), 1440, 360)
    out["paxg_prem_z"] = rz(np.log(ffill(closes["PAXGUSDT"], limit=5)) - lx, 1440, 360)
    out["xaut_prem_z"] = rz(np.log(ffill(closes["XAUTUSDT"], limit=5)) - lx, 1440, 360)
    return out


# --- masks / calendars -----------------------------------------------------------------------------

def _local_minutes(m, tz):
    """(weekday, minute of day) in a time zone for bucket CLOSE times (m + 1) * 60 s."""
    t = pd.to_datetime((np.asarray(m) + 1) * MIN_US, unit="us", utc=True).tz_convert(tz)
    return t.weekday.to_numpy(), (t.hour * 60 + t.minute).to_numpy(), t.date


def masks(m):
    """Calendar masks at T = (m + 1) * 60 s.

    us_cash_closed  NYSE cash session (Mon-Fri 09:30-16:00 New York) not running at T.
    ev_macro_T      T is a scheduled US release minute: 08:30 or 10:00 New York on weekdays, or
                    14:00 New York on an FOMC statement day (FOMC_2025_2027). Rows for H53 (before).
    ev_macro_T1     T is one minute after a release minute (the release bar has closed): H50/H51.
    ev_open_T       T is a session open: 00:00 UTC (Tokyo 09:00), 08:00 London, 09:30 New York (weekdays).
    """
    wd, mm, dates = _local_minutes(m, NY)
    cash = (wd < 5) & (mm >= 570) & (mm < 960)
    fomc = np.isin(np.array([d.isoformat() for d in dates]), FOMC_2025_2027)
    rel = (wd < 5) & ((mm == 510) | (mm == 600) | (fomc & (mm == 840)))
    rel1 = np.r_[False, rel[:-1]] if len(rel) else rel
    wdl, ml, _ = _local_minutes(m, LON)
    utc_min = ((np.asarray(m) + 1) % 1440)
    utc_wd = pd.to_datetime((np.asarray(m) + 1) * MIN_US, unit="us", utc=True).weekday.to_numpy()
    opn = ((utc_wd < 5) & (utc_min == 0)) | ((wdl < 5) & (ml == 480)) | ((wd < 5) & (mm == 570))
    return {"us_cash_closed": ~cash, "ev_macro_T": rel, "ev_macro_T1": rel1, "ev_open_T": opn}


def build(m, k_xau, flow, prem, funding, met, bd, closes):
    """All bucket features as a DataFrame indexed by m (float32)."""
    out = price_flow(k_xau)
    liq = out.pop("_liq_move")
    v_total = k_xau["volume"].to_numpy(float)
    if flow is not None:
        out.update(micro(flow, v_total))
    out.update(premium_funding(m, prem, funding))
    out.update(metrics_features(m, met, out["bn_close"], liq))
    out.update(depth_features(m, bd))
    out.update(cross_asset(m, closes, out["bn_close"]))
    out.update(masks(m))
    F = pd.DataFrame(out, index=pd.Index(m, name="m"))
    fl = [c for c in F.columns if F[c].dtype == float and c != "bn_close"]
    F[fl] = F[fl].astype("float32")
    return F
