"""Cleaning, clock policies, the joint-session mask and grid sampling.

CFD stale-stamp policies (`dup_policy`), because agg_dom stamps every depth event with the
most recent SPOT time, so a burst of depth events can share one stamp while the price moves:

    "last"   keep the last row per stamp (the state after every event carrying it). It moves
             later information back to the earlier stamp, i.e. it biases TOWARD THE CFD LEADING.
             Default, and the conservative choice for a "Binance leads" claim.
    "first"  keep the first row per stamp; later same-stamp updates are dropped and their
             information shows up at the next distinct stamp (biases toward Binance leading).
    "spread" keep every row, spreading same-stamp rows evenly between the stamp and the next
             distinct stamp (a guess at their true time).

`clock="ingest"` replaces the broker stamp by Kusto ingestion_time() (robustness only: it is
batched and lags by ~0.75 s median). `max_ingest_lag_s` drops rows whose ingestion lag is
larger (frozen/replayed stamps).
"""
import numpy as np
import pandas as pd

US = 1_000_000
HOUR_US = 3600 * US
DAY_US = 86400 * US

# CFD daily maintenance / rollover window (UTC) excluded from the joint sample: the broker
# stops quoting ~21:55 and reopens ~23:05, and spreads are wide either side.
ROLLOVER_UTC = (21 * 60 + 50, 23 * 60 + 10)   # minutes of day, [start, end)
SESSIONS = {"asia": (23, 7), "london": (7, 13), "newyork": (13, 21)}   # UTC hours, [start, end)


def session_of(t_us):
    h = (np.asarray(t_us) // HOUR_US) % 24
    out = np.full(h.shape, "other", dtype=object)
    out[(h >= 23) | (h < 7)] = "asia"
    out[(h >= 7) & (h < 13)] = "london"
    out[(h >= 13) & (h < 21)] = "newyork"
    return out


# --- CFD ---------------------------------------------------------------------------

def clean_cfd(df, dup_policy="last", clock="broker", max_ingest_lag_s=None):
    """CFD tick frame: t_us, bid, ask, mid, lmid (log mid), spread, it_us; sorted by time."""
    d = df[(df["bid"] > 0) & (df["ask"] >= df["bid"])].copy()
    if max_ingest_lag_s is not None:
        d = d[(d["it_us"] - d["t_us"]) <= max_ingest_lag_s * US]
    if clock == "ingest":
        d["t_us"] = d["it_us"]
        d = d.sort_values(["t_us", "seq"], kind="stable")
        d = d.drop_duplicates("t_us", keep="last")
    elif clock == "broker":
        d = d.sort_values(["t_us", "seq"], kind="stable")
        if dup_policy == "last":
            d = d.drop_duplicates("t_us", keep="last")
        elif dup_policy == "first":
            d = d.drop_duplicates("t_us", keep="first")
        elif dup_policy == "spread":
            t = d["t_us"].to_numpy()
            grp = np.r_[0, np.cumsum(t[1:] != t[:-1])]
            first = np.r_[True, t[1:] != t[:-1]]
            uniq_t = t[first]
            nxt = np.r_[uniq_t[1:], uniq_t[-1] + 1000]
            size = np.bincount(grp)
            rank = np.arange(len(t)) - np.flatnonzero(first)[grp]
            step = (nxt[grp] - t) / size[grp]
            d["t_us"] = (t + rank * np.minimum(step, 1000)).astype("int64")   # never spread > 1 ms apart
            d = d.drop_duplicates("t_us", keep="last")
        else:
            raise ValueError(dup_policy)
    else:
        raise ValueError(clock)
    d["mid"] = (d["bid"] + d["ask"]) / 2
    d["lmid"] = np.log(d["mid"])
    d["spread"] = d["ask"] - d["bid"]
    return d[["t_us", "bid", "ask", "mid", "lmid", "spread", "it_us"]].reset_index(drop=True)


def clock_diagnostics(raw):
    """Per-day clock facts for a raw CFD frame (before de-duplication)."""
    d = raw.sort_values("seq", kind="stable")
    lag = (d["it_us"] - d["t_us"]) / US
    day = pd.to_datetime(d["t_us"], unit="us", utc=True).dt.floor("D").dt.date
    t = d["t_us"].to_numpy()
    back = np.r_[False, np.diff(t) < 0]
    dup = d.duplicated("t_us", keep="first").to_numpy()
    mid = ((d["bid"] + d["ask"]) / 2).to_numpy()
    dup_move = dup & np.r_[False, mid[1:] != mid[:-1]]
    f = pd.DataFrame({"day": day.to_numpy(), "lag": lag.to_numpy(), "back": back,
                      "dup": dup, "dup_move": dup_move})
    g = f.groupby("day")
    out = pd.DataFrame({
        "rows": g.size(),
        "ingest_lag_min_s": g["lag"].min(),
        "ingest_lag_p01_s": g["lag"].quantile(0.01),
        "ingest_lag_p50_s": g["lag"].median(),
        "ingest_lag_p99_s": g["lag"].quantile(0.99),
        "ingest_lag_max_s": g["lag"].max(),
        "frac_lag_gt_5s": g["lag"].apply(lambda s: float((s > 5).mean())),
        "frac_dup_stamp": g["dup"].mean(),
        "frac_dup_stamp_price_moved": g["dup_move"].mean(),
        "n_backwards_stamps": g["back"].sum(),
    })
    return out.reset_index()


# --- Binance -------------------------------------------------------------------------

def binance_touch_mid(trades):
    """Tick series of a mid proxy from trades (no quotes in the archive).

    A taker buy fills at the ask, a taker sell at the bid; after a sweep the last fill price
    is the new touch. The proxy mid is the average of the last taker-buy price and the last
    taker-sell price, falling back to the last trade price when the two cross (stale side).
    One row per distinct time stamp (the state after the last trade in that ms).
    """
    t = trades["t_us"].to_numpy()
    p = trades["price"].to_numpy()
    s = trades["side"].to_numpy()
    ask = pd.Series(np.where(s > 0, p, np.nan)).ffill().to_numpy()
    bid = pd.Series(np.where(s < 0, p, np.nan)).ffill().to_numpy()
    mid = (ask + bid) / 2
    bad = ~np.isfinite(mid) | (ask < bid)
    mid = np.where(bad, p, mid)
    last = np.r_[t[1:] != t[:-1], True]
    out = pd.DataFrame({"t_us": t[last], "mid": mid[last], "last": p[last]})
    out["lmid"] = np.log(out["mid"])
    return out


def bookticker_mid(bt):
    """Mid from live bn_book_ticker (QuestDB): one row per distinct ts."""
    d = bt.sort_values(["t_us", "update_id"], kind="stable").drop_duplicates("t_us", keep="last")
    out = pd.DataFrame({"t_us": d["t_us"].to_numpy(), "mid": ((d["bid_px"] + d["ask_px"]) / 2).to_numpy()})
    out["lmid"] = np.log(out["mid"])
    return out


# --- joint session --------------------------------------------------------------------

def gaps_to_intervals(t, t_start, t_end, max_gap_us):
    """Intervals inside [t_start, t_end) not spanned by an inter-tick gap > max_gap."""
    t = np.asarray(t)
    t = t[(t >= t_start) & (t < t_end)]
    if len(t) < 2:
        return np.empty((0, 2), dtype="int64")
    big = np.flatnonzero(np.diff(t) > max_gap_us)
    starts = np.r_[t[0], t[big + 1]]
    ends = np.r_[t[big], t[-1]]
    return np.c_[starts, ends].astype("int64")


def intersect(a, b):
    """Intersection of two sorted, disjoint interval lists."""
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i, 0], b[j, 0]), min(a[i, 1], b[j, 1])
        if lo < hi:
            out.append((lo, hi))
        if a[i, 1] < b[j, 1]:
            i += 1
        else:
            j += 1
    return np.array(out, dtype="int64").reshape(-1, 2)


def rollover_free(t_start, t_end):
    """[t_start, t_end) minus the daily rollover window, and minus Sat/Sun CFD closure."""
    out = []
    d0 = (t_start // DAY_US) * DAY_US
    for d in range(d0, t_end + DAY_US, DAY_US):
        out.append((d + ROLLOVER_UTC[1] * 60 * US - DAY_US, d + ROLLOVER_UTC[0] * 60 * US))
    iv = np.array(out, dtype="int64")
    iv[:, 0] = np.maximum(iv[:, 0], t_start)
    iv[:, 1] = np.minimum(iv[:, 1], t_end)
    return iv[iv[:, 1] > iv[:, 0]]


def joint_intervals(cfd_t, bn_t, t_start, t_end, max_gap_s=30, min_len_s=300):
    """Times when both venues quote: no CFD or Binance gap > max_gap, outside the rollover."""
    g = max_gap_s * US
    iv = intersect(gaps_to_intervals(cfd_t, t_start, t_end, g),
                   gaps_to_intervals(bn_t, t_start, t_end, g))
    iv = intersect(iv, rollover_free(t_start, t_end))
    return iv[(iv[:, 1] - iv[:, 0]) >= min_len_s * US]


def in_intervals(t, iv):
    """Boolean: t inside some [start, end] of iv."""
    if len(iv) == 0:
        return np.zeros(np.shape(t), dtype=bool)
    k = np.searchsorted(iv[:, 0], t, side="right") - 1
    ok = k >= 0
    kk = np.clip(k, 0, None)
    return ok & (np.asarray(t) <= iv[kk, 1])


def interval_id(t, iv):
    """Index of the interval containing t, or -1."""
    k = np.searchsorted(iv[:, 0], t, side="right") - 1
    kk = np.clip(k, 0, None)
    inside = (k >= 0) & (np.asarray(t) <= iv[kk, 1])
    return np.where(inside, k, -1)


# --- grids ----------------------------------------------------------------------------

def prev_tick(t, x, g):
    """x at the last tick with time <= g (NaN before the first tick)."""
    k = np.searchsorted(t, g, side="right") - 1
    out = np.asarray(x, dtype=float)[np.clip(k, 0, None)]
    out[k < 0] = np.nan
    return out


def hour_grid(iv, dt_us, min_valid_frac=0.25):
    """Full-hour grids (so positions align in time across lags) for every hour touched by iv.

    Returns g (grid times), hour id per point, and `valid` (point and its predecessor are in
    the same joint interval, so the return ending at the point is usable). Hours whose valid
    share is below min_valid_frac are dropped.
    """
    if len(iv) == 0:
        return np.empty(0, "int64"), np.empty(0, "int64"), np.empty(0, bool)
    hours = np.unique(np.concatenate([np.arange(a // HOUR_US, b // HOUR_US + 1) for a, b in iv]))
    n = HOUR_US // dt_us
    g = (hours[:, None] * HOUR_US + np.arange(n)[None, :] * dt_us).ravel()
    hid = np.repeat(hours, n)
    ida = interval_id(g, iv)
    idb = interval_id(g - dt_us, iv)
    valid = (ida >= 0) & (ida == idb)
    share = np.bincount(np.searchsorted(hours, hid), weights=valid, minlength=len(hours)) / n
    keep_h = hours[share >= min_valid_frac]
    m = np.isin(hid, keep_h)
    return g[m], hid[m], valid[m]


def grid_returns(a_t, a_lp, b_t, b_lp, iv, dt_us, min_valid_frac=0.25):
    """Log returns of two tick series on a common full-hour grid; invalid points are 0.

    Returns dict(g, hour, valid, ra, rb). Previous-tick sampling at each grid point.
    """
    g, hid, valid = hour_grid(iv, dt_us, min_valid_frac)
    pa = prev_tick(a_t, a_lp, g)
    pb = prev_tick(b_t, b_lp, g)
    pa0 = prev_tick(a_t, a_lp, g - dt_us)
    pb0 = prev_tick(b_t, b_lp, g - dt_us)
    ra, rb = pa - pa0, pb - pb0
    ok = valid & np.isfinite(ra) & np.isfinite(rb)
    return {"g": g, "hour": hid, "valid": ok,
            "ra": np.where(ok, ra, 0.0), "rb": np.where(ok, rb, 0.0)}
