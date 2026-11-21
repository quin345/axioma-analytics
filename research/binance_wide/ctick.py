"""Historical cTrader XAUUSD quotes from QuestDB `ct_tick` (written by the tick backfill), read-only.

Contract (2026-11-20 brief): ct_tick(ts TIMESTAMP us = cTrader tick time, broker SYMBOL
('icmarketssc' | 'acgmarkets'), account SYMBOL, symbol_id SYMBOL, symbol SYMBOL ('XAUUSD'),
side SYMBOL ('bid' | 'ask'), price DOUBLE in real units); ct_backfill_log(ts, broker, symbol_id,
side, day, rows, status, detail).

Bid and ask arrive as separate rows (cTrader tick history is per side). `quotes()` rebuilds a
quote series by an as-of merge: at every time stamp where either side ticks, bid = last bid at or
before it, ask = last ask at or before it (both must exist; crossed quotes dropped). The result
has the leadlag.prep.clean_cfd layout (t_us, bid, ask, mid, lmid, spread, it_us), so every
CFD-tick consumer in this repo works unchanged. it_us = t_us (there is no ingestion clock).

Source switch (`source="questdb" | "fabric" | "auto"`, default env AXIOMA_RESEARCH_SOURCE or auto):
Fabric holds the same table as `market.ct_tick`; auto reads Fabric for days starting more than 20 h
ago (ct_tick leaves QuestDB in P9). Ticks sharing a time stamp come back ordered by price in
Fabric (QuestDB: arrival order), which can change which of two same-stamp ticks merge_quotes keeps.
"""
import json
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

from common import fabric as F
from leadlag import questdb as Q

US = 1_000_000


def _exec(sql, timeout=60):
    url = f"{Q.URL}/exec?{urllib.parse.urlencode({'query': sql})}"
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def status(source=None):
    """Rows / first / last per (broker, side); None if the table does not exist. Fabric for
    source "fabric" and "auto" (the whole history lives there), QuestDB for "questdb"."""
    if F.check_source(source) != "questdb":
        try:
            d = F.query("SELECT broker, side, MIN(ts) t0, MAX(ts) t1, COUNT_BIG(*) n FROM market.ct_tick "
                        "GROUP BY broker, side")
        except Exception as e:
            return {"error": str(e)}
        d["t0"], d["t1"] = d["t0"].map(F.iso_us), d["t1"].map(F.iso_us)
        return d.to_dict("records")
    try:
        res = _exec("select broker, side, min(ts) t0, max(ts) t1, count() n from ct_tick group by broker, side")
    except Exception as e:   # QuestDB down
        return {"error": str(e)}
    if "error" in res:
        return None
    cols = [c["name"] for c in res["columns"]]
    return [dict(zip(cols, r)) for r in res["dataset"]]


def _day(broker, side, a, b, src):
    if src == "fabric":
        sql = (f"SELECT {F.us('ts')} t_us, price FROM market.ct_tick WHERE broker = {F.symbol_literal(broker)} "
               f"AND side = {F.symbol_literal(side)} AND symbol = 'XAUUSD' "
               f"AND ts >= {F.ts_literal(a)} AND ts < {F.ts_literal(b)} ORDER BY ts, price")
        return F.read_chunk(sql, t1=b)
    F.stats["questdb_chunks"] += 1
    sql = (f"select cast(ts as long) t_us, price from ct_tick where broker = '{broker}' and side = '{side}' "
           f"and symbol = 'XAUUSD' and ts >= '{a.isoformat()}' and ts < '{b.isoformat()}' order by ts")
    return Q.sql_csv(sql)


def _fetch(broker, side, a, b, source):
    """One chunk from the routed source; in auto mode an empty chunk (or an unreachable QuestDB)
    is retried on the other source."""
    src = F.route(source, a)
    try:
        d = _day(broker, side, a, b, src)
    except Exception:
        if source != "auto" or src == "fabric":
            raise
        d = pd.DataFrame()
    if len(d) or source != "auto":
        return d
    F.stats["fallbacks"] += 1
    try:
        return _day(broker, side, a, b, F.other(src))
    except Exception:
        if src == "fabric":
            return d
        raise


def load_side(broker, side, start, end, chunk="1D", source=None):
    source = F.check_source(source)
    parts = []
    for a in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), pd.Timestamp(end))
        d = _fetch(broker, side, a, b, source)
        if len(d):
            parts.append(d)
    if not parts:
        return pd.DataFrame({"t_us": pd.Series(dtype="int64"), "price": pd.Series(dtype=float)})
    d = pd.concat(parts, ignore_index=True)
    d["t_us"] = d["t_us"].astype("int64")
    if len(d) and not (9.0e14 < np.median(d["t_us"]) < 4.2e15):
        raise ValueError("ct_tick ts is not in microseconds")
    return d


def merge_quotes(bid, ask):
    """As-of merge of separate bid / ask tick series into quotes (clean_cfd layout)."""
    b = bid.sort_values("t_us", kind="stable").drop_duplicates("t_us", keep="last")
    a = ask.sort_values("t_us", kind="stable").drop_duplicates("t_us", keep="last")
    t = np.union1d(b["t_us"].to_numpy(), a["t_us"].to_numpy())
    kb = np.searchsorted(b["t_us"].to_numpy(), t, side="right") - 1
    ka = np.searchsorted(a["t_us"].to_numpy(), t, side="right") - 1
    ok = (kb >= 0) & (ka >= 0)
    bb = np.where(ok, b["price"].to_numpy()[np.clip(kb, 0, None)], np.nan)
    aa = np.where(ok, a["price"].to_numpy()[np.clip(ka, 0, None)], np.nan)
    ok &= (bb > 0) & (aa >= bb)
    d = pd.DataFrame({"t_us": t[ok].astype("int64"), "bid": bb[ok], "ask": aa[ok]})
    d["mid"] = (d["bid"] + d["ask"]) / 2
    d["lmid"] = np.log(d["mid"])
    d["spread"] = d["ask"] - d["bid"]
    d["it_us"] = d["t_us"]
    return d.reset_index(drop=True)


def quotes(broker, start, end, source=None):
    return merge_quotes(load_side(broker, "bid", start, end, source=source),
                        load_side(broker, "ask", start, end, source=source))
