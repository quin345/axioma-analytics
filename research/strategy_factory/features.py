"""1-minute bars, the registered features, controls and targets (point in time).

build(src, symbol) takes a sources dict (sources.load_all, its "late" sub-dict, or a synthetic one in tests)
and returns one frame indexed by bucket m (bar close T = (m + 1) min). A feature at T uses only rows <= m of
the inputs, each of which holds only data stamped before T (sources.py); targets use rows > m. Missing inputs
give NaN columns (a hypothesis whose input is missing simply has no valid days).
"""
import math

import numpy as np
import pandas as pd

from . import registry as R
from .sources import MIN_US

VAP_BINS, VA_SHARE = 60, 0.70


def rz(s, w, minp):
    """Rolling z over w bars (min_periods minp, ddof 1); the bar itself is included (known at T)."""
    r = s.rolling(w, min_periods=minp)
    sd = r.std(ddof=1)
    return (s - r.mean()) / sd.where(sd > 0)


def _profile(px, w):
    from binance5m.bars import profile
    return profile(px, w, bins=VAP_BINS)


def poc_dist(close, high, low, vol, window=60, min_bars=45):
    """(close - POC) / (VA_high - VA_low) of the last `window` bars (typical price weighted by volume)."""
    tp = ((high + low + close) / 3).to_numpy(float)
    v = vol.to_numpy(float)
    c = close.to_numpy(float)
    ok = np.isfinite(tp) & np.isfinite(v)
    out = np.full(len(c), np.nan)
    csum = np.r_[0, np.cumsum(ok)]
    for i in range(window - 1, len(c)):
        a = i - window + 1
        if csum[i + 1] - csum[a] < min_bars or not np.isfinite(c[i]):
            continue
        sl = slice(a, i + 1)
        k = ok[sl]
        poc, lo, hi, tot = _profile(tp[sl][k], v[sl][k])
        if tot > 0 and np.isfinite(lo) and hi > lo:
            out[i] = (c[i] - poc) / (hi - lo)
    return pd.Series(out, index=close.index)


def seasonal_absr(absr, m, days=20, minp=3):
    """Mean abs 1m return at the same UTC hour over the previous `days` days (no look-ahead)."""
    m = np.asarray(m, dtype="int64")
    day, hour = m // 1440, (m // 60) % 24
    d = pd.DataFrame(dict(day=day, hour=hour, a=np.asarray(absr, float)))
    tab = d.groupby(["day", "hour"])["a"].mean().unstack("hour")
    tab = tab.reindex(np.arange(tab.index.min(), tab.index.max() + 1))
    prior = tab.rolling(days, min_periods=minp).mean().shift(1)
    s = prior.stack(future_stack=True)
    return s.reindex(pd.MultiIndex.from_arrays([day, hour])).to_numpy()


def _col(src, key, col, m):
    f = src.get(key)
    if f is None or col not in f:
        return pd.Series(np.nan, index=m)
    return f[col].reindex(m).astype(float)


def build(src, symbol, horizons=R.HORIZONS, with_poc=True):
    m = np.asarray(src["m"], dtype="int64")
    kl = src["kl"].reindex(m)
    F = pd.DataFrame(index=pd.Index(m, name="m"))
    close, high, low = kl["close"].astype(float), kl["high"].astype(float), kl["low"].astype(float)
    vol, tbv, cnt = kl["volume"].astype(float), kl["tbv"].astype(float), kl["count"].astype(float)
    lp = np.log(close)
    F["close"], F["high"], F["low"] = close, high, low
    r1 = 1e4 * lp.diff()
    absr = r1.abs()
    ret = lambda n: 1e4 * (lp - lp.shift(n))      # noqa: E731
    F["r1"] = r1
    F["ctl_ret_1"], F["ctl_ret_5"] = r1, ret(5)
    rv = lambda n: absr.rolling(n, min_periods=max(2, n // 2)).mean()   # noqa: E731
    F["ctl_rv_15"] = rv(15)
    F["ctl_seas"] = seasonal_absr(absr.to_numpy(), m)
    hl = np.log(high / low)
    F["park"] = np.sqrt(hl ** 2 / (4 * math.log(2)))            # per-bar relative vol (stop sizing)

    # targets (rows > m only)
    for h in horizons:
        F[f"fwd_ret_{h}"] = 1e4 * (lp.shift(-h) - lp)
        fv = sum(absr.shift(-k) for k in range(1, h + 1))
        F[f"fwd_vol_{h}"] = fv

    # core features
    F["f_rev_1"] = -r1
    F["f_mom_15"], F["f_mom_60"] = ret(15), ret(60)
    hi60, lo60 = high.rolling(60, min_periods=45).max(), low.rolling(60, min_periods=45).min()
    F["f_range_rev_60"] = -(2 * (close - lo60) / (hi60 - lo60).where(hi60 > lo60) - 1)
    F["f_poc_rev_60"] = -poc_dist(close, high, low, vol) if with_poc else np.nan
    F["f_flow_1"] = ((2 * tbv - vol) / vol.where(vol > 0))
    sv, st = vol.rolling(15, min_periods=12).sum(), tbv.rolling(15, min_periods=12).sum()
    flow15 = (2 * st - sv) / sv.where(sv > 0)
    F["f_flow_15"] = flow15
    F["f_absorb_15"] = rz(flow15, 1440, 360) - rz(ret(15), 1440, 360)
    F["f_prem_rev"] = -rz(_col(src, "prem", "close", m), 240, 60)
    F["f_index_lead"] = 1e4 * np.log(_col(src, "idx", "close", m)).diff() - r1
    nb, na = _col(src, "depth", "n_bid1", m), _col(src, "depth", "n_ask1", m)
    tot = nb + na
    F["f_depth_imb_1"] = (nb - na) / tot.where(tot > 0)
    F["f_thin_book"] = -rz(np.log(tot.where(tot > 0)), 1440, 360)
    F["f_act_z"] = rz(np.log1p(cnt), 60, 15)
    rv15, rv240 = rv(15), rv(240)
    F["f_vol_ratio"] = np.log(rv15.where(rv15 > 0) / rv240.where(rv240 > 0))
    F["f_oi_shock"] = rz(_col(src, "metrics", "doi", m).abs(), 1440, 360)
    F["f_rv_15"] = rv15

    # collector tier
    F["f_l5_imb"] = _col(src, "coll", "l5_imb", m)
    F["f_micro_dev"] = _col(src, "coll", "micro_dev", m)
    F["f_spread_z"] = rz(_col(src, "coll", "spread_rel", m), 60, 15)
    F["bn_spread_rel"] = _col(src, "coll", "spread_rel", m)

    # cross-venue / cross-asset
    cm = _col(src, "cfd", "mid_close", m)
    F["cfd_mid"], F["cfd_high"], F["cfd_low"] = cm, _col(src, "cfd", "mid_high", m), _col(src, "cfd", "mid_low", m)
    F["cfd_spread_rel"] = _col(src, "cfd", "spread_rel", m)
    F["f_cfd_basis"] = -rz(1e4 * (lp - np.log(cm)), 240, 60)
    F["f_cfd_lead"] = 1e4 * np.log(cm).diff() - r1
    oc = _col(src, "other", "close", m)
    F["f_btc_lead"] = 1e4 * np.log(oc).diff() - r1
    F["f_ethbtc_rev"] = -rz(lp - np.log(oc), 240, 60)

    t = pd.to_datetime((m + 1) * MIN_US, unit="us", utc=True)
    start = t - pd.Timedelta(minutes=1)
    F["T"] = t
    F["day"] = start.floor("D").tz_localize(None).to_numpy()
    F["hour"] = (m // 60)                                     # 1-hour block id (bars by start time)
    F.attrs["symbol"] = symbol
    return F


def segments(F, split=None):
    """Segment label per bar from the registered calendar (by the UTC day of the bar start)."""
    split = R.SPLIT if split is None else split
    lab = pd.Series("outside", index=F.index, dtype=object)
    day = pd.to_datetime(F["day"])
    for name, (a, b) in split.items():
        if b is None:
            sel = day >= pd.Timestamp(a)
        else:
            sel = (day >= pd.Timestamp(a)) & (day <= pd.Timestamp(b))
        lab[sel.to_numpy()] = name
    return lab
