"""Assemble the analysis frames for a tier: the 1-minute panel, the closure (F7) table and the
funding-settlement (H24) table.

Every Binance input is requested through tiers.guard (no Tier B data outside --tier confirm).
"""
import numpy as np
import pandas as pd

from . import archive as A
from . import features as Fx
from . import minute as Mn
from .own import CfdQuotes, ProxyIndex
from .registry import HORIZONS
from .tiers import guard

US = 1_000_000
MIN_US = 60 * US
CROSS = ("XAGUSDT", "XPTUSDT", "PAXGUSDT", "XAUTUSDT", "BTCUSDT", "SPYUSDT", "QQQUSDT", "CLUSDT")


def binance_inputs(start, end, tier, warm_days=3, log=print, with_flow=True, with_depth=True):
    guard(pd.Timestamp(end) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1), tier)
    s = (pd.Timestamp(start) - pd.Timedelta(days=warm_days)).strftime("%Y-%m-%d")
    m = Mn.bucket_range(s, end)
    k = Mn.klines_grid("XAUUSDT", "klines", m)
    idx = Mn.klines_grid("XAUUSDT", "indexPriceKlines", m)
    prem = Mn.klines_grid("XAUUSDT", "premiumIndexKlines", m)
    closes = {c: Mn.klines_grid(c, "klines", m)["close"].to_numpy(float) for c in CROSS}
    log(f"klines: {len(m)} buckets, XAU rows {int(k['close'].notna().sum())}")
    flow = Mn.flow_grid(m, log=log) if with_flow else None
    log("aggTrades minute flow ready" if with_flow else "aggTrades skipped")
    fund = A.load_funding("XAUUSDT", s, end)
    met, _ = A.load_daily_range("metrics", "XAUUSDT", s, end)
    bd = None
    if with_depth:
        bd, _ = A.load_daily_range("bookDepth", "XAUUSDT", s, end)
    log(f"funding {len(fund)}, metrics {len(met)}, bookDepth {0 if bd is None else len(bd)} rows")
    F = Fx.build(m, k, flow, prem, fund, met, bd, closes)
    extra = {"idx_close": idx["close"].to_numpy(float), "vol": k["volume"].to_numpy(float),
             "tbv": k["taker_buy_volume"].to_numpy(float), "closes": closes, "funding": fund}
    return m, F, extra


def own_dependent(F, own, idx_close):
    """F1 features that need the own price: divergence, basis z, index-vs-own gap z."""
    out = {}
    p = own.p_T
    ctr = own.controls()
    for w in (1, 5, 15):
        out[f"div_{w}m"] = F[f"bn_ret_{w}m"].to_numpy(float) - ctr[f"own_ret_{w}"]
    basis = (np.log(F["bn_close"].to_numpy(float)) - p) * 1e4
    basis = np.where(own.open_, basis, np.nan)
    gap = np.where(own.open_, (np.log(idx_close) - p) * 1e4, np.nan) if isinstance(own, CfdQuotes) else \
        np.full(len(p), np.nan)
    # rolling z over open rows only (bar grid of the own market)
    o = own.open_
    for w, mp in ((60, 15), (240, 60)):
        z = np.full(len(p), np.nan)
        z[o] = Fx.rz(basis[o], w, mp)
        out[f"basis_z{w}"] = z
        g = np.full(len(p), np.nan)
        g[o] = Fx.rz(gap[o], w, mp)
        out[f"idxgap_z{w}"] = g
    return out, ctr


def build_panel(m, F, extra, own, start, end, horizons=HORIZONS):
    od, ctr = own_dependent(F, own, extra["idx_close"])
    tg = own.targets(horizons)
    P = pd.DataFrame({"m": m, "T": (m + 1) * MIN_US, "open": own.open_, "sess": own.sess})
    P = pd.concat([P, F.reset_index(drop=True), pd.DataFrame(od), pd.DataFrame(ctr), pd.DataFrame(tg)], axis=1)
    # event-time features (NaN outside their rows)
    P["ev_bn_ret_1m"] = np.where(P["ev_macro_T1"], P["bn_ret_1m"], np.nan)
    P["ev_div_1m"] = np.where(P["ev_macro_T1"], P["div_1m"], np.nan)
    P["ev_bn_ret_60m"] = np.where(P["ev_open_T"], P["bn_ret_60m"], np.nan)
    P["ev_bn_act_z"] = np.where(P["ev_macro_T"], P["ev_bn_act_z"], np.nan)
    a = pd.Timestamp(start).value // 1000
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000
    keep = (P["T"] >= a) & (P["T"] < b) & P["open"] & np.isfinite(P["bn_close"])
    P = P[keep].reset_index(drop=True)
    P["day"] = P["T"] // (86400 * US)
    P["hour"] = P["T"] // (3600 * US)
    P["month"] = pd.to_datetime(P["T"], unit="us").dt.strftime("%Y-%m")
    return P


def stale1(F):
    """Robustness: every bucket feature from one bucket earlier."""
    G = F.shift(1)
    for c in ("us_cash_closed", "ev_macro_T", "ev_macro_T1", "ev_open_T"):
        G[c] = F[c]
    G["bn_close"] = F["bn_close"]
    return G


# --- F7 closures ----------------------------------------------------------------------------------

def closures(m, F, extra, own, start, end):
    """One row per closure of the own market inside [start, end]."""
    a = pd.Timestamp(start).value // 1000
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000
    bn = np.log(F["bn_close"].to_numpy(float))
    v, tbv = np.nan_to_num(extra["vol"]), np.nan_to_num(extra["tbv"])
    r1 = np.r_[np.nan, np.diff(bn)] * 1e4
    lx = {s: np.log(Fx.ffill(extra["closes"][s], 5)) for s in ("XAGUSDT", "PAXGUSDT", "BTCUSDT")}

    def at(arr, t):            # value of the bucket ending at or before t
        k = np.searchsorted(m, t // MIN_US - 1)
        return arr[k] if 0 <= k < len(m) and m[k] == t // MIN_US - 1 else np.nan

    rows = []
    for c in own.cl:
        if not (a <= c["t_open"] < b):
            continue
        dur_h = (c["t_open"] - c["t_close"]) / 3.6e9
        if dur_h > 100:            # longer than a long weekend: data hole, not a closure
            continue
        t0, t1 = c["t_close"], c["t_open"]
        e0 = t1 + MIN_US                         # gap measured at reopen + 1 minute
        es = t1 + own.event_entry_us             # drift start (trade entry)
        p_close = own.price_after(np.array([t0]))[0] if not isinstance(own, ProxyIndex) else \
            own.price_at_bucket(np.array([c["m_close"]]))[0]
        p_e0 = own.price_after(np.array([e0]))[0]
        p_es = own.price_after(np.array([es]))[0]
        row = {"t_close": t0, "t_open": t1, "dur_h": dur_h, "type": "weekend" if dur_h >= 24 else "break",
               "gap": (p_e0 - p_close) * 1e4}
        row["absgap"] = abs(row["gap"])
        for k in (5, 15, 60):
            row[f"drift_{k}"] = (own.price_after(np.array([es + k * MIN_US]))[0] - p_es) * 1e4
        # closure-window features end at the reopen t1 (buckets ending <= t1): nothing from the
        # first minute of trading, which the gap (measured at t1 + 1 min) also contains
        row["cl_bn_ret"] = (at(bn, t1) - at(bn, t0)) * 1e4
        # state at the gap measurement (t1 + 1 min) predicts the drift that starts later (es)
        row["cl_resid"] = (at(bn, e0) - at(bn, t0)) * 1e4 - row["gap"]
        row["ro_basis"] = (at(bn, e0) - p_e0) * 1e4
        k0, k1 = np.searchsorted(m, t0 // MIN_US), np.searchsorted(m, t1 // MIN_US)
        seg = r1[k0:k1]
        row["cl_bn_rv"] = float(np.sqrt(np.nansum(seg ** 2))) if len(seg) else np.nan
        V = v[k0:k1].sum()
        row["cl_tfi"] = (2 * tbv[k0:k1].sum() - V) / V if V > 0 else np.nan
        row["cl_xag_ret"] = (at(lx["XAGUSDT"], t1) - at(lx["XAGUSDT"], t0)) * 1e4
        row["cl_paxg_ret"] = (at(lx["PAXGUSDT"], t1) - at(lx["PAXGUSDT"], t0)) * 1e4
        row["cl_btc_ret"] = (at(lx["BTCUSDT"], t1) - at(lx["BTCUSDT"], t0)) * 1e4
        row["rv_reopen_15"] = own.event_rv(np.array([e0]), 15)[0]
        row["spr_reopen_5"] = own.event_spread(np.array([t1]), 5)[0]
        rows.append(row)
    D = pd.DataFrame(rows)
    if len(D):
        D["day"] = D["t_open"] // (86400 * US)
        D["month"] = pd.to_datetime(D["t_open"], unit="us").dt.strftime("%Y-%m")
    return D


def funding_events(m, F, own, start, end):
    """H24: every 4-hourly settlement S with the own market open from S - 30 min to S."""
    a = pd.Timestamp(start).value // 1000
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000
    S = np.arange((a // (4 * 3600 * US) + 1) * 4 * 3600 * US, b, 4 * 3600 * US, dtype="int64")
    T = S - 30 * MIN_US
    mm = T // MIN_US - 1
    k = np.searchsorted(m, mm)
    ok = (k < len(m)) & (m[np.clip(k, 0, len(m) - 1)] == mm)
    kk = np.clip(k, 0, len(m) - 1)
    f = np.where(ok, F["neg_pred_funding"].to_numpy(float)[kk], np.nan)
    kS = np.clip(np.searchsorted(m, S // MIN_US - 1), 0, len(m) - 1)
    live = ok & own.open_[kk] & own.open_[kS] & (own.sess[kk] == own.sess[kS])
    y = (own.price_after(S) - own.price_after(T, own.event_entry_us - MIN_US)) * 1e4
    D = pd.DataFrame({"S": S, "neg_pred_funding": f, "pre_settle_ret": np.where(live, y, np.nan)})
    D["day"] = D["S"] // (86400 * US)
    D["month"] = pd.to_datetime(D["S"], unit="us").dt.strftime("%Y-%m")
    return D[live].reset_index(drop=True)
