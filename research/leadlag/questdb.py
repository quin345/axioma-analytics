"""Live Binance tables from the local QuestDB (written by the collector), via the REST /exp
CSV export. Contract (all timestamps TIMESTAMP in microseconds; designated `ts` = Binance
transaction time T, `event_ts` = E, `recv_ts` = local receive time):

    bn_book_ticker(ts, event_ts, recv_ts, symbol, update_id, bid_px, bid_qty, ask_px, ask_qty)
    bn_agg_trade(ts, event_ts, recv_ts, symbol, agg_id, price, qty, first_trade_id,
                 last_trade_id, is_buyer_maker)
    bn_depth_snapshot(ts, recv_ts, symbol, snapshot_id, side, level, price, qty)  (top 5 per side)
    bn_book_l5(ts, event_ts, recv_ts, symbol, final_update_id, bid_px_1..5, bid_qty_1..5,
               ask_px_1..5, ask_qty_1..5, bid_qty_sum_5, ask_qty_sum_5, mid, microprice)
               -- the live book table since 2026-11-21; a row only when the top 5 changed
    bn_depth_update(...) and bn_book_l2(... 10 levels ..., bid_qty_sum_10, ask_qty_sum_10, ...)
               -- RETIRED 2026-11-21: not written any more, old rows age out of QuestDB (TTL);
                  bn_book_l2 is still read as a fallback for earlier windows (first 5 levels)
    bn_mark_price(ts, recv_ts, symbol, mark_px, index_px, est_settle_px, funding_rate, next_funding_ts)
    bn_collector_event(ts, symbol, kind, detail)

Every frame comes back with int64 microsecond columns t_us (= ts), e_us (= event_ts) and
r_us (= recv_ts) where present. aggTrades are mapped to the archive layout (side, n_fills)
so the same feature code runs on both sources. Read-only: only SELECTs are issued.
"""
import io
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

URL = "http://127.0.0.1:9000"
TS_COLS = {"ts": "t_us", "event_ts": "e_us", "recv_ts": "r_us"}

_COLUMNS = {
    "bn_book_ticker": ["ts", "event_ts", "recv_ts", "update_id", "bid_px", "bid_qty", "ask_px", "ask_qty"],
    "bn_agg_trade": ["ts", "event_ts", "recv_ts", "agg_id", "price", "qty", "first_trade_id",
                     "last_trade_id", "is_buyer_maker"],
    "bn_book_l2": (["ts", "event_ts", "recv_ts", "final_update_id"]
                   + [f"{s}_{k}_{m}" for s in ("bid", "ask") for k in ("px", "qty") for m in range(1, 11)]
                   + ["bid_qty_sum_10", "ask_qty_sum_10", "mid", "microprice"]),
    "bn_book_l5": (["ts", "event_ts", "recv_ts", "final_update_id"]
                   + [f"{s}_{k}_{m}" for s in ("bid", "ask") for k in ("px", "qty") for m in range(1, 6)]
                   + ["bid_qty_sum_5", "ask_qty_sum_5", "mid", "microprice"]),
    "bn_mark_price": ["ts", "recv_ts", "mark_px", "index_px", "est_settle_px", "funding_rate"],
    "bn_collector_event": ["ts", "kind", "detail"],
}


def _get(path, params, timeout=300):
    url = f"{URL}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def sql_csv(sql):
    return pd.read_csv(io.BytesIO(_get("/exp", {"query": sql})))


def table_exists(name):
    try:
        import json
        res = json.loads(_get("/exec", {"query": f"select count() from {name}"}, timeout=30))
        return "error" not in res
    except Exception:
        return False


def coverage(tables=tuple(_COLUMNS), symbol="XAUUSDT"):
    """rows / first / last per table (or the error) for the report's data section."""
    import json
    out = []
    for t in tables:
        try:
            q = f"select count() n, min(ts) t0, max(ts) t1 from {t}"
            if t != "bn_collector_event":
                q += f" where symbol = '{symbol}'"
            res = json.loads(_get("/exec", {"query": q}, timeout=30))
            if "error" in res:
                out.append({"table": t, "rows": 0, "first": None, "last": None, "note": res["error"]})
            else:
                n, t0, t1 = res["dataset"][0]
                out.append({"table": t, "rows": n, "first": t0, "last": t1, "note": ""})
        except Exception as e:  # QuestDB down
            out.append({"table": t, "rows": 0, "first": None, "last": None, "note": f"unreachable: {e}"})
    return out


def _select(table, cols, start, end, symbol):
    sel = ", ".join(f"cast({c} as long) {TS_COLS[c]}" if c in TS_COLS else c for c in cols)
    where = f"ts >= '{pd.Timestamp(start).isoformat()}' and ts < '{pd.Timestamp(end).isoformat()}'"
    if table != "bn_collector_event":
        where += f" and symbol = '{symbol}'"
    return f"select {sel} from {table} where {where} order by ts"


def load(table, start, end, symbol="XAUUSDT", chunk="1h"):
    """A table between start and end (UTC), pulled in time chunks."""
    cols = _COLUMNS[table]
    parts = []
    for a in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), pd.Timestamp(end))
        df = sql_csv(_select(table, cols, a, b, symbol))
        if len(df):
            parts.append(df)
    if not parts:
        return pd.DataFrame(columns=[TS_COLS.get(c, c) for c in cols])
    df = pd.concat(parts, ignore_index=True)
    for c in TS_COLS.values():
        if c in df:
            df[c] = df[c].astype("int64")
    return df


def load_aggtrades(start, end, symbol="XAUUSDT"):
    """bn_agg_trade in the archive layout: t_us, price, qty, n_fills, side, agg_id (+ e_us, r_us)."""
    d = load("bn_agg_trade", start, end, symbol)
    if d.empty:
        return pd.DataFrame(columns=["t_us", "price", "qty", "n_fills", "side", "agg_id", "e_us", "r_us"])
    maker = d["is_buyer_maker"].astype(str).str.lower().isin(["true", "t", "1"])
    out = pd.DataFrame({"t_us": d["t_us"], "price": d["price"].astype(float), "qty": d["qty"].astype(float),
                        "n_fills": (d["last_trade_id"] - d["first_trade_id"] + 1).astype("int32"),
                        "side": np.where(maker, -1, 1).astype("int8"), "agg_id": d["agg_id"],
                        "e_us": d["e_us"], "r_us": d["r_us"]})
    return out.sort_values(["t_us", "agg_id"], kind="stable").reset_index(drop=True)


def latency_diagnostics(df):
    """recv - event and event - transaction time (ms): network+clock offset and Binance's own lag."""
    out = {}
    if {"r_us", "e_us"} <= set(df.columns) and len(df):
        x = (df["r_us"] - df["e_us"]) / 1000
        out["recv_minus_event_ms"] = {q: float(x.quantile(q)) for q in (0.0, 0.01, 0.5, 0.99)}
    if {"e_us", "t_us"} <= set(df.columns) and len(df):
        x = (df["e_us"] - df["t_us"]) / 1000
        out["event_minus_txn_ms"] = {q: float(x.quantile(q)) for q in (0.0, 0.01, 0.5, 0.99)}
    return out


def load_book_ticker_compact(start, end, symbol="XAUUSDT", bucket_us=10_000, chunk="1h"):
    """bn_book_ticker reduced to `bucket_us` buckets (~380 updates/s raw is ~33M rows/day).

    Per bucket: last quote (t_us = time of the last update in the bucket, update_id, bid/ask
    px/qty) and `ofi` = sum of the per-update Cont-Kukanov-Stoikov OFI over the bucket's
    updates, computed on the RAW sequence (carried across chunk boundaries), so window sums
    of `ofi` are exact at bucket resolution.
    """
    from .ofi import cks_ofi
    cols = _COLUMNS["bn_book_ticker"]
    parts, prev = [], None
    for a in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), pd.Timestamp(end))
        d = sql_csv(_select("bn_book_ticker", cols, a, b, symbol))
        if d.empty:
            continue
        d = d.sort_values(["t_us", "update_id"], kind="stable").reset_index(drop=True)
        if prev is not None:
            d = pd.concat([prev, d], ignore_index=True)
        e = cks_ofi(d["bid_px"], d["bid_qty"], d["ask_px"], d["ask_qty"])
        if prev is not None:
            d, e = d.iloc[1:].reset_index(drop=True), e[1:]
        prev = d.iloc[[-1]]
        d["ofi"] = e
        d["bucket"] = d["t_us"] // bucket_us
        g = d.groupby("bucket", sort=True)
        last = g.tail(1).set_index("bucket")
        last["ofi"] = g["ofi"].sum()
        last["n_updates"] = g.size()
        parts.append(last.reset_index(drop=True))
    if not parts:
        return pd.DataFrame(columns=["t_us", "e_us", "r_us", "update_id", "bid_px", "bid_qty",
                                     "ask_px", "ask_qty", "ofi", "n_updates"])
    out = pd.concat(parts, ignore_index=True)
    for c in ("t_us", "e_us", "r_us"):
        out[c] = out[c].astype("int64")
    return out


def load_l2_features(start, end, symbol="XAUUSDT", chunk="1h"):
    """bn_book_l5 (the live table since 2026-11-21) reduced to per-update features (mlofi,
    depth_imb, micro_dev), chunk by chunk. A chunk with no bn_book_l5 rows falls back to the
    retired bn_book_l2 (only while its rows are still inside the QuestDB TTL), using its first
    5 levels so both sources give the same 5-level features. Changed-top-only rows: see
    ofi.l2_feature_frame."""
    from .ofi import l2_feature_frame
    cols5 = _COLUMNS["bn_book_l5"]
    cols2 = [c for c in _COLUMNS["bn_book_l2"] if not c.endswith(tuple(f"_{m}" for m in range(6, 11)))
             and not c.endswith("_sum_10")]
    has5, has2 = table_exists("bn_book_l5"), table_exists("bn_book_l2")
    parts, prev = [], None
    for a in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), pd.Timestamp(end))
        d = sql_csv(_select("bn_book_l5", cols5, a, b, symbol)) if has5 else pd.DataFrame()
        if d.empty and has2:
            d = sql_csv(_select("bn_book_l2", cols2, a, b, symbol))
        if d.empty:
            continue
        d = d.sort_values("t_us", kind="stable").reset_index(drop=True)
        parts.append(l2_feature_frame(d, prev, levels=5))
        prev = d.iloc[[-1]]
    if not parts:
        return pd.DataFrame(columns=["t_us", "mlofi", "depth_imb", "micro_dev", "e_us", "r_us"])
    out = pd.concat(parts, ignore_index=True)
    for c in ("t_us", "e_us", "r_us"):
        if c in out:
            out[c] = out[c].astype("int64")
    return out
