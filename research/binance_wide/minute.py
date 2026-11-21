"""Binance inputs on a dense 1-minute bucket grid (bucket m = [m*60 s, (m+1)*60 s), UTC).

A bucket is complete at (m + 1) * 60 s (kline close_time + 1 ms). Features at a bar close T use
buckets m <= T/60 s - 1 only (see registry: usable at D - L for any L <= 2 s).

    klines_grid(sym, kind)   close / volume / taker_buy_volume / count per bucket (NaN = no row)
    flow_grid(start, end)    XAUUSDT aggTrades micro-aggregates per bucket (counts by side,
                             taker-order sizes, large orders, sweeps), cached per day
"""
import numpy as np
import pandas as pd

from leadlag import ofi

from . import archive as A

US = 1_000_000
MIN_US = 60 * US
DAY_MIN = 1440


def bucket_range(start, end):
    """Bucket ids from start (UTC day) to end (inclusive UTC day)."""
    a = pd.Timestamp(start).value // 1000 // MIN_US
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000 // MIN_US
    return np.arange(a, b, dtype="int64")


def klines_grid(sym, kind, m):
    """Columns close, volume, taker_buy_volume, count reindexed on bucket ids m."""
    s = pd.Timestamp(int(m[0]) * MIN_US, unit="us").strftime("%Y-%m-%d")
    e = pd.Timestamp(int(m[-1]) * MIN_US, unit="us").strftime("%Y-%m-%d")
    df, _ = A.load_klines(kind, sym, s, e)
    cols = ["close", "volume", "taker_buy_volume", "count"]
    if df.empty:
        return pd.DataFrame(np.nan, index=m, columns=cols)
    df = df.assign(m=df["open_us"] // MIN_US).drop_duplicates("m").set_index("m")
    return df[cols].reindex(m)


# --- XAUUSDT aggTrades micro-aggregates -----------------------------------------------------

FLOW_COLS = ["n_buy", "n_sell", "ev_buy_n", "ev_sell_n", "ev_buy_size", "ev_sell_size",
             "big_signed", "sweep_signed", "qty"]


def minute_flow_day(trades, big_thr):
    """Per-bucket aggregates of one day's aggTrades (lead-lag layout)."""
    if trades is None or len(trades) == 0:
        return pd.DataFrame(columns=["m"] + FLOW_COLS)
    m = trades["t_us"].to_numpy() // MIN_US
    s = trades["side"].to_numpy()
    q = trades["qty"].to_numpy(float)
    d = pd.DataFrame({"m": m, "n_buy": (s > 0).astype(int), "n_sell": (s < 0).astype(int), "qty": q})
    g = d.groupby("m").sum()
    ev = ofi.taker_events(trades)
    em = ev["t_us"].to_numpy() // MIN_US
    es = ev["side"].to_numpy().astype(float)
    sz = ev["size"].to_numpy(float)
    e = pd.DataFrame({"m": em, "ev_buy_n": (es > 0).astype(int), "ev_sell_n": (es < 0).astype(int),
                      "ev_buy_size": np.where(es > 0, sz, 0.0), "ev_sell_size": np.where(es < 0, sz, 0.0),
                      "big_signed": np.where(sz >= big_thr, es * sz, 0.0),
                      "sweep_signed": np.where(ev["levels"].to_numpy() >= 2, es, 0.0)})
    g = g.join(e.groupby("m").sum(), how="outer").fillna(0.0)
    return g.reset_index()[["m"] + FLOW_COLS], ev


def flow_grid(m, sym="XAUUSDT", log=None):
    """aggTrades micro-aggregates on buckets m. The large-order threshold of day d is the 99th
    percentile of taker-order size on day d - 1 (no look-ahead); inf on the first day."""
    days = pd.date_range(pd.Timestamp(int(m[0]) * MIN_US, unit="us").normalize(),
                         pd.Timestamp(int(m[-1]) * MIN_US, unit="us").normalize(), freq="D")
    out_dir = A.PARSED_DIR / "minute_flow"
    out_dir.mkdir(parents=True, exist_ok=True)
    parts, prev_q = [], None
    for d in days:
        key = d.strftime("%Y-%m-%d")
        p = out_dir / f"{sym}-{key}.parquet"
        if p.exists():
            x = pd.read_parquet(p)
            qf = out_dir / f"{sym}-{key}.q99"
            prev_q = float(qf.read_text()) if qf.exists() else None
            parts.append(x)
            continue
        if d < pd.Timestamp(A.ONBOARD.get(sym, "2000-01-01")):
            continue
        try:
            tr = A.aggtrades_day(sym, d)
        except A.ArchiveMissing:
            if log:
                log(f"aggTrades missing {key}")
            continue
        thr = prev_q if prev_q is not None and np.isfinite(prev_q) else np.inf
        x, ev = minute_flow_day(tr, thr)
        q99 = float(np.quantile(ev["size"], 0.99)) if len(ev) > 100 else np.nan
        x.to_parquet(p, index=False)
        (out_dir / f"{sym}-{key}.q99").write_text(repr(q99))
        prev_q = q99
        parts.append(x)
    if not parts:
        return pd.DataFrame(np.nan, index=m, columns=FLOW_COLS)
    f = pd.concat(parts, ignore_index=True).drop_duplicates("m").set_index("m")
    return f[FLOW_COLS].reindex(m)
