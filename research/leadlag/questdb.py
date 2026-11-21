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

Source switch: every loader takes `source="questdb" | "fabric" | "auto"` (default: env
AXIOMA_RESEARCH_SOURCE, else "auto"). Fabric holds the same tables as `market.<name>` (same
columns, datetime2(6) UTC for the TIMESTAMP columns); auto reads Fabric for any chunk starting
more than 20 h ago (QuestDB keeps 24 h only, from P9), QuestDB for newer chunks, and tries the
other source when the first returns nothing. See research/common/fabric.py.

Every frame comes back with int64 microsecond columns t_us (= ts), e_us (= event_ts) and
r_us (= recv_ts) where present. aggTrades are mapped to the archive layout (side, n_fills)
so the same feature code runs on both sources. Read-only: only SELECTs are issued.
"""
import io
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

from common import fabric as F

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


def _coverage_questdb(t, symbol, after=None):
    import json
    try:
        conds = []
        if t != "bn_collector_event":
            conds.append(f"symbol = '{symbol}'")
        if after:
            conds.append(f"ts > '{after}'")
        q = f"select count() n, min(ts) t0, max(ts) t1 from {t}" + (" where " + " and ".join(conds) if conds else "")
        res = json.loads(_get("/exec", {"query": q}, timeout=30))
        if "error" in res:
            return {"table": t, "rows": 0, "first": None, "last": None, "note": res["error"]}
        n, t0, t1 = res["dataset"][0]
        return {"table": t, "rows": n, "first": t0, "last": t1, "note": ""}
    except Exception as e:  # QuestDB down
        return {"table": t, "rows": 0, "first": None, "last": None, "note": f"unreachable: {e}"}


def _coverage_fabric(t, symbol):
    try:
        if not F.table_exists(f"market.{t}"):
            return {"table": t, "rows": 0, "first": None, "last": None, "note": "not in Fabric"}
        q = f"SELECT COUNT_BIG(*) n, MIN(ts) t0, MAX(ts) t1 FROM market.{F.ident(t)}"
        if t != "bn_collector_event":
            q += f" WHERE symbol = {F.symbol_literal(symbol)}"
        r = F.query(q).iloc[0]
        return {"table": t, "rows": int(r["n"]), "first": F.iso_us(r["t0"]), "last": F.iso_us(r["t1"]), "note": ""}
    except Exception as e:
        return {"table": t, "rows": 0, "first": None, "last": None, "note": f"fabric error: {e}"}


def coverage(tables=tuple(_COLUMNS), symbol="XAUUSDT", source=None):
    """rows / first / last per table (or the error) for the report's data section. auto = Fabric
    plus the QuestDB rows newer than Fabric's last row (rows therefore count each row once)."""
    source = F.check_source(source)
    out = []
    for t in tables:
        if source == "questdb":
            out.append(_coverage_questdb(t, symbol))
            continue
        f = _coverage_fabric(t, symbol)
        if source == "fabric":
            out.append(f)
            continue
        q = _coverage_questdb(t, symbol, after=f["last"])
        if not f["rows"]:
            out.append(_coverage_questdb(t, symbol))
        else:
            out.append({"table": t, "rows": f["rows"] + (q["rows"] or 0), "first": f["first"],
                        "last": q["last"] or f["last"],
                        "note": "fabric + questdb" + (f" ({q['note']})" if q["note"] else "")})
    return out


# tie-break after ts so a Fabric read has a deterministic order (QuestDB keeps arrival order)
_TIE = {"bn_book_ticker": "update_id", "bn_agg_trade": "agg_id", "bn_book_l2": "final_update_id",
        "bn_book_l5": "final_update_id", "bn_collector_event": "kind"}


def _select(table, cols, start, end, symbol):
    sel = ", ".join(f"cast({c} as long) {TS_COLS[c]}" if c in TS_COLS else c for c in cols)
    where = f"ts >= '{pd.Timestamp(start).isoformat()}' and ts < '{pd.Timestamp(end).isoformat()}'"
    if table != "bn_collector_event":
        where += f" and symbol = '{symbol}'"
    return f"select {sel} from {table} where {where} order by ts"


def _select_fabric(table, cols, a, b, symbol):
    """The same chunk from Fabric `market.<table>`: int64 microsecond aliases like `_select`."""
    sel = ", ".join(f"{F.us(c)} {TS_COLS[c]}" if c in TS_COLS else c for c in cols)
    where = f"ts >= {F.ts_literal(a)} AND ts < {F.ts_literal(b)}"
    if table != "bn_collector_event":
        where += f" AND symbol = {F.symbol_literal(symbol)}"
    order = "ts" + (f", {_TIE[table]}" if table in _TIE else "")
    return f"SELECT {sel} FROM market.{F.ident(table)} WHERE {where} ORDER BY {order}"


def _has(table, src):
    return table_exists(table) if src == "questdb" else F.table_exists(f"market.{table}")


def _one(table, cols, a, b, symbol, src, missing_ok):
    if missing_ok and not _has(table, src):
        return pd.DataFrame()
    if src == "fabric":
        return F.read_chunk(_select_fabric(table, cols, a, b, symbol), t1=b)
    F.stats["questdb_chunks"] += 1
    return sql_csv(_select(table, cols, a, b, symbol))


def _fetch(table, cols, a, b, symbol, source=None, missing_ok=False):
    """One time chunk of `table` from the routed source (see module doc); in auto mode an empty
    chunk is retried on the other source (an unreachable QuestDB counts as empty)."""
    source = F.check_source(source)
    src = F.route(source, a)
    try:
        d = _one(table, cols, a, b, symbol, src, missing_ok)
    except Exception:
        if source != "auto" or src == "fabric":
            raise
        d = pd.DataFrame()
    if len(d) or source != "auto":
        return d
    F.stats["fallbacks"] += 1
    try:
        return _one(table, cols, a, b, symbol, F.other(src), missing_ok)
    except Exception:
        if src == "fabric":     # the other is QuestDB, which may be down or lack the window
            return d
        raise


def load(table, start, end, symbol="XAUUSDT", chunk="1h", source=None):
    """A table between start and end (UTC), pulled in time chunks."""
    cols = _COLUMNS[table]
    parts = []
    for a in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), pd.Timestamp(end))
        df = _fetch(table, cols, a, b, symbol, source)
        if len(df):
            parts.append(df)
    if not parts:
        return pd.DataFrame(columns=[TS_COLS.get(c, c) for c in cols])
    df = pd.concat(parts, ignore_index=True)
    for c in TS_COLS.values():
        if c in df:
            df[c] = df[c].astype("int64")
    return df


def load_aggtrades(start, end, symbol="XAUUSDT", source=None):
    """bn_agg_trade in the archive layout: t_us, price, qty, n_fills, side, agg_id (+ e_us, r_us)."""
    d = load("bn_agg_trade", start, end, symbol, source=source)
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


def load_book_ticker_compact(start, end, symbol="XAUUSDT", bucket_us=10_000, chunk="1h", source=None):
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
        d = _fetch("bn_book_ticker", cols, a, b, symbol, source)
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


def load_l2_features(start, end, symbol="XAUUSDT", chunk="1h", source=None):
    """bn_book_l5 (the live table since 2026-11-21) reduced to per-update features (mlofi,
    depth_imb, micro_dev), chunk by chunk. A chunk with no bn_book_l5 rows falls back to the
    retired bn_book_l2 (only while its rows are still inside the QuestDB TTL), using its first
    5 levels so both sources give the same 5-level features. Changed-top-only rows: see
    ofi.l2_feature_frame."""
    from .ofi import l2_feature_frame
    cols5 = _COLUMNS["bn_book_l5"]
    cols2 = [c for c in _COLUMNS["bn_book_l2"] if not c.endswith(tuple(f"_{m}" for m in range(6, 11)))
             and not c.endswith("_sum_10")]
    parts, prev = [], None
    for a in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), pd.Timestamp(end))
        d = _fetch("bn_book_l5", cols5, a, b, symbol, source, missing_ok=True)
        if d.empty:
            d = _fetch("bn_book_l2", cols2, a, b, symbol, source, missing_ok=True)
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
