"""Binance factors at each CFD bar close T, using only Binance data stamped <= A = T - lag.

All times are int64 microseconds (UTC). Every function takes the cut-off array `A` (or computes it
from T and lag) explicitly, so the no-look-ahead rule is enforced in one place per source:

  trades / mid ticks   event time t <= A                      (window (A - w, A])
  bookDepth snapshot   t + 1 s <= A  (1-second stamps)       (age <= 120 s, else NaN)
  1-minute klines      close_time + 1 ms <= A  (closed klines only)
  metrics (5 min)      create_time + metrics_lag <= A  (default 360 s: a row stamped X describes [X, X+5 min);
                       the original 60 s default leaked up to 4 min of the future, fixed 2026-11-21)
  live L2 rows         t <= A

Factor orientation follows hypotheses.py (positive -> higher CFD return predicted).
"""
import numpy as np
import pandas as pd

from leadlag import ofi
from leadlag.prep import US, prev_tick
from pipeline.features import _rolling_z

ZW = 60                      # rolling z window (bars), min_periods 15, as the 1-minute bot
DEPTH_MAX_AGE_US = 120 * US
DEPTH_STAMP_RES_US = 1 * US
KLINE_CLOSE_PAD_US = 1000    # close_time is x.999 s; the kline is complete 1 ms later


def window_sum(t, v, A, w_us):
    """sum of v over events with t in (A - w, A]; t sorted."""
    c = np.r_[0.0, np.cumsum(np.asarray(v, dtype=float))]
    hi = np.searchsorted(t, A, side="right")
    lo = np.searchsorted(t, A - w_us, side="right")
    return c[hi] - c[lo]


def _ratio(a, b):
    return np.divide(a, b, out=np.full_like(a, np.nan, dtype=float), where=b > 0)


# --- B1 / B5 / B10 / B11: Binance mid ---------------------------------------------------------

def mid_returns(bt, bl, A, windows_s=(5, 15, 30, 60)):
    out = {}
    p0 = prev_tick(bt, bl, A)
    for w in windows_s:
        out[f"bn_ret_{w}s"] = (p0 - prev_tick(bt, bl, A - w * US)) * 1e4
    return out


# --- B2 / B8: trade flow ------------------------------------------------------------------

def trade_flow(trades, A, windows_s=(15, 60, 300)):
    t = trades["t_us"].to_numpy()
    q = trades["qty"].to_numpy(float)
    s = trades["side"].to_numpy().astype(float)
    out = {}
    for w in windows_s:
        wu = w * US
        tv = window_sum(t, q, A, wu)
        tc = window_sum(t, np.ones_like(s), A, wu)
        out[f"tfi_vol_{w}s"] = np.where(tv > 0, _ratio(window_sum(t, s * q, A, wu), tv), 0.0)
        out[f"tfi_cnt_{w}s"] = np.where(tc > 0, _ratio(window_sum(t, s, A, wu), tc), 0.0)
        if w == 60:
            out["bn_vol_60s"] = tv
            out["bn_cnt_60s"] = tc
    return out


# --- B3: large takers and sweeps -----------------------------------------------------------

def large_flow(events, A, size_thr, w_s=60):
    """events: leadlag.ofi.taker_events frame; size_thr: per-event threshold (array, same length)."""
    t = events["t_us"].to_numpy()
    sz = events["size"].to_numpy(float)
    sd = events["side"].to_numpy().astype(float)
    lv = events["levels"].to_numpy()
    wu = w_s * US
    tot = window_sum(t, sz, A, wu)
    n = window_sum(t, np.ones_like(sz), A, wu)
    big = window_sum(t, np.where(sz >= size_thr, sd * sz, 0.0), A, wu)
    sw = window_sum(t, np.where(lv >= 2, sd, 0.0), A, wu)
    return {"big_flow_60s": np.where(tot > 0, _ratio(big, tot), 0.0),
            "sweep_flow_60s": np.where(n > 0, _ratio(sw, n), 0.0)}


# --- B4: archived depth bands ---------------------------------------------------------------

def depth_wide(bookdepth):
    """Snapshots as rows: t_us, d_m0p2, d_p0p2, d_m1, d_p1, d_m2, d_p2 (cumulative base qty)."""
    if bookdepth is None or len(bookdepth) == 0:
        return pd.DataFrame(columns=["t_us"])
    w = bookdepth.pivot_table(index="t_us", columns="pct", values="depth", aggfunc="last")
    out = pd.DataFrame({"t_us": w.index.to_numpy().astype("int64")})
    for p, name in ((0.2, "0p2"), (1.0, "1"), (2.0, "2")):
        out[f"d_m{name}"] = w[-p].to_numpy() if -p in w else np.nan
        out[f"d_p{name}"] = w[p].to_numpy() if p in w else np.nan
    return out


def depth_imbalance(wide, A):
    out = {}
    if len(wide) == 0:
        return {f"depth_imb_{n}": np.full(len(A), np.nan) for n in ("0p2", "1", "2")}
    avail = wide["t_us"].to_numpy() + DEPTH_STAMP_RES_US
    k = np.searchsorted(avail, A, side="right") - 1
    ok = (k >= 0)
    kk = np.clip(k, 0, None)
    ok &= (A - avail[kk]) <= DEPTH_MAX_AGE_US
    for n in ("0p2", "1", "2"):
        b, a = wide[f"d_m{n}"].to_numpy()[kk], wide[f"d_p{n}"].to_numpy()[kk]
        v = _ratio(b - a, b + a)
        out[f"depth_imb_{n}"] = np.where(ok, v, np.nan)
    return out


# --- B4 live: bn_book_l5 (5 levels; bn_book_l2 before 2026-11-21, read as 5) -----------------------------------------------------------------------

def l2_factors(l2, A, w_s=60):
    """l2: leadlag.ofi.l2_feature_frame output (t_us, mlofi, depth_imb, micro_dev)."""
    if l2 is None or len(l2) == 0:
        return {"l2_depth_imb_10": np.full(len(A), np.nan), "l2_mlofi_60s": np.full(len(A), np.nan)}
    t = l2["t_us"].to_numpy()
    di = prev_tick(t, l2["depth_imb"].to_numpy(float), A)
    k = np.searchsorted(t, A, side="right") - 1
    di = np.where((k >= 0) & ((A - t[np.clip(k, 0, None)]) <= 10 * US), di, np.nan)
    m = window_sum(t, np.nan_to_num(l2["mlofi"].to_numpy(float)), A, w_s * US)
    return {"l2_depth_imb_10": di, "l2_mlofi_60s": m}


# --- B6: premium ----------------------------------------------------------------------------------

def premium_signal(kl, A, mean_bars=60, z_bars=1440, z_min=360):
    """kl: 1-minute premium series (close_us, close). Signal = -z(60-bar mean vs 1440 bars)."""
    if kl is None or len(kl) == 0:
        return {"neg_premium_z": np.full(len(A), np.nan), "premium_bp": np.full(len(A), np.nan)}
    k = kl.sort_values("close_us")
    c = pd.Series(k["close"].to_numpy(float))
    m = c.rolling(mean_bars, min_periods=mean_bars // 2).mean()
    z = (m - m.rolling(z_bars, min_periods=z_min).mean()) / m.rolling(z_bars, min_periods=z_min).std()
    avail = k["close_us"].to_numpy() + KLINE_CLOSE_PAD_US
    idx = np.searchsorted(avail, A, side="right") - 1
    ok = idx >= 0
    ii = np.clip(idx, 0, None)
    ok &= (A - avail[ii]) <= 5 * 60 * US
    return {"neg_premium_z": np.where(ok, -z.to_numpy()[ii], np.nan),
            "premium_bp": np.where(ok, c.to_numpy()[ii] * 1e4, np.nan)}


# --- B7: open interest ---------------------------------------------------------------------------

def oi_signal(metrics, bt, bl, A, metrics_lag_us=360 * US):
    if metrics is None or len(metrics) == 0:
        return {"oi_flow": np.full(len(A), np.nan)}
    m = metrics.sort_values("t_us").reset_index(drop=True)
    t = m["t_us"].to_numpy()
    lo = np.log(m["oi"].to_numpy(float))
    d = np.r_[np.nan, np.diff(lo)]
    d[np.r_[False, np.diff(t) != 5 * 60 * US]] = np.nan       # only consecutive 5-minute rows
    dz = _rolling_z(pd.Series(d), ZW).to_numpy()
    r5 = prev_tick(bt, bl, t) - prev_tick(bt, bl, t - 5 * 60 * US)
    sig = dz * np.sign(r5)
    avail = t + metrics_lag_us
    k = np.searchsorted(avail, A, side="right") - 1
    ok = (k >= 0)
    kk = np.clip(k, 0, None)
    ok &= (A - avail[kk]) <= 10 * 60 * US
    return {"oi_flow": np.where(ok, sig[kk], np.nan)}


# --- assembly ------------------------------------------------------------------------------------

def size_thresholds(events, prev_events, q=0.99):
    """Per-event big-size threshold: the previous day's q-quantile (no look-ahead)."""
    thr = float(np.quantile(prev_events["size"], q)) if prev_events is not None and len(prev_events) > 100 \
        else np.inf
    return np.full(len(events), thr), thr


def point_factors(T, lag_us, entry_us, bn_mid, trades=None, events=None, size_thr=None,
                  depth=None, l2=None, premium=None, metrics=None, cfd=None, metrics_lag_us=360 * US):
    """Point-in-time factors for bar closes T (one day or any span). bn_mid: (t_us, lmid).

    Returns a DataFrame aligned with T. Rolling z-scores over bars are added later (finalise), on
    the full bar grid.
    """
    T = np.asarray(T, dtype="int64")
    A = T - lag_us
    bt, bl = bn_mid["t_us"].to_numpy(), bn_mid["lmid"].to_numpy()
    out = {"T": T}
    out.update(mid_returns(bt, bl, A))
    if trades is not None:
        out.update(trade_flow(trades, A))
    if events is not None:
        out.update(large_flow(events, A, size_thr))
    if depth is not None:
        out.update(depth_imbalance(depth, A))
    if l2 is not None:
        out.update(l2_factors(l2, A))
    if premium is not None:
        out.update(premium_signal(premium, A))
    if metrics is not None:
        out.update(oi_signal(metrics, bt, bl, A, metrics_lag_us))
    p0 = prev_tick(bt, bl, A)
    out["bn_lmid_A"] = p0
    out["bn_age_s"] = _age(bt, A)
    if cfd is not None:
        c0 = cfd.at(T)
        out["basis_bp"] = (p0 - c0) * 1e4
        out["div_60s"] = out["bn_ret_60s"] - (c0 - cfd.at(T - 60 * US)) * 1e4
    # B10: Binance move after T, visible at T + N - lag (N = 1, 2 s and the entry time)
    for name, n_us in (("x_1s", 1 * US), ("x_2s", 2 * US), ("x_entry", entry_us)):
        out[name] = (prev_tick(bt, bl, T + n_us - lag_us) - prev_tick(bt, bl, T)) * 1e4
    return pd.DataFrame(out)


def _age(t, A):
    k = np.searchsorted(t, A, side="right") - 1
    return np.where(k >= 0, (A - t[np.clip(k, 0, None)]) / US, np.inf)


def finalise(F):
    """Rolling-z factors on the full bar grid (F sorted by T, gaps as NaN rows)."""
    F = F.sort_values("T").reset_index(drop=True)
    if "basis_bp" in F:
        F["basis_z"] = _rolling_z(F["basis_bp"], ZW)
    if "bn_vol_60s" in F:
        F["bn_act_vol_z"] = _rolling_z(np.log1p(F["bn_vol_60s"]), ZW)
        F["bn_act_cnt_z"] = _rolling_z(np.log1p(F["bn_cnt_60s"]), ZW)
    return F
