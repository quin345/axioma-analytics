"""Order-flow features. Every feature at decision time g uses only events with time <= g.

Trade flow (archive or live aggTrades):
    trade_flow_windows  normalised signed volume and signed count over trailing windows
    taker_events        aggTrades grouped into taker orders (same ms, same side): size,
                        number of price levels walked (sweep), fills
Book flow (live only):
    cks_ofi             Cont-Kukanov-Stoikov (2014) L1 order-flow imbalance per update
    mlofi               the same per level 1..L (Xu, Gould & Howison 2019, multi-level OFI)
    depth_imbalance     (sum bid - sum ask) / (sum bid + sum ask) over levels 1..L
    microprice_dev      microprice - mid, in bp of mid
"""
import numpy as np
import pandas as pd

from .prep import US


def _window_sum(t, v, g, w_us):
    """sum of v over events with t in (g - w, g]. t sorted."""
    c = np.r_[0.0, np.cumsum(v)]
    hi = np.searchsorted(t, g, side="right")
    lo = np.searchsorted(t, g - w_us, side="right")
    return c[hi] - c[lo]


def trade_flow_windows(trades, g, windows_s=(1, 5, 30, 60)):
    """tfi_vol_w = (buy - sell) / (buy + sell) volume, tfi_cnt_w same for counts (0 if no trades)."""
    t = trades["t_us"].to_numpy()
    q = trades["qty"].to_numpy()
    s = trades["side"].to_numpy().astype(float)
    out = {}
    for w in windows_s:
        wu = int(w * US)
        sv = _window_sum(t, s * q, g, wu)
        tv = _window_sum(t, q, g, wu)
        sc = _window_sum(t, s, g, wu)
        tc = _window_sum(t, np.ones_like(s), g, wu)
        out[f"tfi_vol_{w}s"] = np.divide(sv, tv, out=np.zeros_like(sv), where=tv > 0)
        out[f"tfi_cnt_{w}s"] = np.divide(sc, tc, out=np.zeros_like(sc), where=tc > 0)
        out[f"vol_{w}s"] = tv
    return pd.DataFrame(out)


def taker_events(trades):
    """One row per taker order proxy: consecutive aggTrades with the same ms and side.

    size (sum qty), levels (distinct prices walked), fills (sum of fills), first/last price.
    """
    t = trades["t_us"].to_numpy()
    s = trades["side"].to_numpy()
    new = np.r_[True, (t[1:] != t[:-1]) | (s[1:] != s[:-1])]
    gid = np.cumsum(new) - 1
    d = pd.DataFrame({"gid": gid, "t_us": t, "side": s, "qty": trades["qty"].to_numpy(),
                      "price": trades["price"].to_numpy(), "n_fills": trades["n_fills"].to_numpy()})
    agg = d.groupby("gid", sort=True).agg(t_us=("t_us", "first"), side=("side", "first"),
                                          size=("qty", "sum"), levels=("price", "nunique"),
                                          fills=("n_fills", "sum"), p_first=("price", "first"),
                                          p_last=("price", "last"))
    return agg.reset_index(drop=True)


def event_flow_windows(events, g, mask, name, windows_s=(1, 5, 30, 60)):
    """Signed count of the selected taker events over trailing windows."""
    e = events[mask]
    t = e["t_us"].to_numpy()
    s = e["side"].to_numpy().astype(float)
    return pd.DataFrame({f"{name}_{w}s": _window_sum(t, s, g, int(w * US)) for w in windows_s})


def expanding_day_threshold(events, q=0.99):
    """Per-event size threshold from all PREVIOUS days (the first day uses itself)."""
    day = events["t_us"].to_numpy() // (86400 * US)
    out = np.empty(len(events))
    days = np.unique(day)
    size = events["size"].to_numpy()
    for i, d in enumerate(days):
        ref = size[day < d] if i > 0 else size[day == d]
        out[day == d] = np.quantile(ref, q)
    return out


# --- book flow (live) ----------------------------------------------------------------

def cks_ofi(bid_px, bid_qty, ask_px, ask_qty):
    """Per-update L1 OFI e_n (first element 0):

        e_n = 1{Pb_n >= Pb_{n-1}} qb_n - 1{Pb_n <= Pb_{n-1}} qb_{n-1}
            - 1{Pa_n <= Pa_{n-1}} qa_n + 1{Pa_n >= Pa_{n-1}} qa_{n-1}
    """
    pb, qb, pa, qa = (np.asarray(v, float) for v in (bid_px, bid_qty, ask_px, ask_qty))
    e = np.zeros(len(pb))
    e[1:] = ((pb[1:] >= pb[:-1]) * qb[1:] - (pb[1:] <= pb[:-1]) * qb[:-1]
             - (pa[1:] <= pa[:-1]) * qa[1:] + (pa[1:] >= pa[:-1]) * qa[:-1])
    return e


def mlofi(l2, levels=10):
    """Per-update OFI for each level 1..L from bn_book_l2 columns; returns (n x L)."""
    return np.column_stack([cks_ofi(l2[f"bid_px_{m}"], l2[f"bid_qty_{m}"],
                                    l2[f"ask_px_{m}"], l2[f"ask_qty_{m}"]) for m in range(1, levels + 1)])


def depth_imbalance(l2, levels=10):
    b = sum(l2[f"bid_qty_{m}"].to_numpy(float) for m in range(1, levels + 1))
    a = sum(l2[f"ask_qty_{m}"].to_numpy(float) for m in range(1, levels + 1))
    return np.divide(b - a, b + a, out=np.zeros_like(b), where=(b + a) > 0)


def microprice_dev_bp(bid_px, bid_qty, ask_px, ask_qty):
    pb, qb, pa, qa = (np.asarray(v, float) for v in (bid_px, bid_qty, ask_px, ask_qty))
    mid = (pb + pa) / 2
    tot = qb + qa
    micro = np.divide(pb * qa + pa * qb, tot, out=mid.copy(), where=tot > 0)
    return (micro - mid) / mid * 1e4


def book_flow_features(book_t, e, g, windows_s=(1, 5, 30, 60), name="ofi", scale=None):
    """Trailing-window sums of per-update OFI (optionally divided by a depth scale)."""
    out = {}
    for w in windows_s:
        v = _window_sum(book_t, e, g, int(w * US))
        out[f"{name}_{w}s"] = v if scale is None else v / scale
    return pd.DataFrame(out)


def last_value(t, x, g):
    k = np.searchsorted(t, g, side="right") - 1
    v = np.asarray(x, float)[np.clip(k, 0, None)]
    v[k < 0] = np.nan
    return v


def l2_feature_frame(l2, prev=None, levels=None):
    """Per-update L2 features: mlofi (sum of level OFIs), depth_imb, micro_dev_bp.

    `prev` is the last raw row of the previous chunk (or None), so OFI differences are exact
    across chunk boundaries; the returned frame has one row per row of `l2`.
    `levels` None = every level the frame has (bn_book_l2: 10, bn_book_l5: 5). Rows that
    repeat an unchanged top of book (bn_book_l5 only stores changes) add 0 to the OFI, so the
    OFI sums are the same as with one row per diff; depth_imb / micro_dev window means are
    over changed rows only.
    """
    if levels is None:
        levels = max(m for m in range(1, 11) if f"bid_px_{m}" in l2 and f"ask_px_{m}" in l2)
    d = l2 if prev is None else pd.concat([prev, l2], ignore_index=True)
    e = mlofi(d, levels).sum(1)
    di = depth_imbalance(d, levels)
    md = microprice_dev_bp(d["bid_px_1"], d["bid_qty_1"], d["ask_px_1"], d["ask_qty_1"])
    k = 0 if prev is None else len(prev)
    out = pd.DataFrame({"t_us": d["t_us"].to_numpy()[k:], "mlofi": e[k:], "depth_imb": di[k:],
                        "micro_dev": md[k:]})
    for c in ("e_us", "r_us"):
        if c in d:
            out[c] = d[c].to_numpy()[k:]
    return out
