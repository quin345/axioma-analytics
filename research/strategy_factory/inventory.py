"""Data inventory per symbol (counts only, no outcome): QuestDB hot tables, Fabric market.* / archive.*,
research caches (main checkout, read-only) and archive reachability. Bounded queries (GROUP BY symbol).
"""
import json
import urllib.request

import pandas as pd

from . import paths as P
from . import sources as SRC

SYMS = ("XAUUSDT", "ETHUSDT", "BTCUSDT")
BN_TABLES = ("bn_book_ticker", "bn_agg_trade", "bn_book_l5", "bn_depth_snapshot", "bn_mark_price")
EXEC = "/" + "exec"


def questdb():
    from leadlag.questdb import _get
    rows = []
    for t in BN_TABLES:
        sql = f"select symbol, min(ts), max(ts), count() from {t} group by symbol"
        res = json.loads(_get(EXEC, dict(query=sql), timeout=120))
        for s, a, b, n in res.get("dataset", []):
            rows.append(dict(store="QuestDB", table=t, key=s, first=a, last=b, rows=n))
    for t in ("ct_depth", "ct_spot"):
        sql = f"select account, symbol_id, min(ts), max(ts), count() from {t} group by account, symbol_id"
        res = json.loads(_get(EXEC, dict(query=sql), timeout=120))
        for acc, sid, a, b, n in res.get("dataset", []):
            rows.append(dict(store="QuestDB", table=t, key=f"{acc}/{sid}", first=a, last=b, rows=n))
    return rows


def fabric():
    F = SRC._fabric()
    rows = []
    for t in BN_TABLES:
        d = F.query(f"SELECT symbol, MIN(ts) a, MAX(ts) b, COUNT_BIG(*) n FROM market.{t} GROUP BY symbol")
        rows += [dict(store="Fabric", table="market." + t, key=r.symbol, first=str(r.a), last=str(r.b), rows=int(r.n))
                 for r in d.itertuples()]
    for t in ("ct_depth", "ct_spot"):
        d = F.query(f"SELECT account, symbol_id, MIN(ts) a, MAX(ts) b, COUNT_BIG(*) n FROM market.{t} "
                    "GROUP BY account, symbol_id")
        rows += [dict(store="Fabric", table="market." + t, key=f"{r.account}/{r.symbol_id}", first=str(r.a),
                      last=str(r.b), rows=int(r.n)) for r in d.itertuples()]
    d = F.query("SELECT broker, symbol_id, MIN(day) a, MAX(day) b, SUM(CAST(rows AS bigint)) n "
                "FROM market.ct_backfill_log WHERE status IN ('ok', 'partial') GROUP BY broker, symbol_id")
    rows += [dict(store="Fabric", table="market.ct_tick (backfill log)", key=f"{r.broker}/{r.symbol_id}",
                  first=str(r.a), last=str(r.b), rows=int(r.n)) for r in d.itertuples()]
    d = F.query("SELECT symbol, kind, MIN(open_time) a, MAX(open_time) b, COUNT_BIG(*) n FROM archive.binance_klines "
                "GROUP BY symbol, kind")
    rows += [dict(store="Fabric", table="archive.binance_klines/" + r.kind, key=r.symbol, first=str(r.a),
                  last=str(r.b), rows=int(r.n)) for r in d.itertuples() if r.symbol in SYMS]
    return rows


def caches():
    sh = P.shared_parsed_dirs()
    rows = []
    for kind in ("klines", "indexPriceKlines", "markPriceKlines", "premiumIndexKlines", "bookDepth", "metrics",
                 "aggTrades"):
        for s in SYMS:
            for label, d in (("main bw cache", sh["bw"] / kind), ("local cache", P.cache_dir() / "archive" / "parsed" / kind)):
                fs = sorted(p.stem for p in d.glob(s + "-*.parquet")) if d.exists() else []
                if fs:
                    rows.append(dict(store=label, table=kind, key=s, first=fs[0][len(s) + 1:],
                                     last=fs[-1][len(s) + 1:], rows=len(fs)))
    return rows


def reachable():
    url = "https://data.binance.vision/data/futures/um/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2026-10.zip.CHECKSUM"
    try:
        req = urllib.request.Request(url, headers=dict([("User-Agent", "research-client/1.0")]))
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200
    except Exception:                                          # noqa: BLE001
        return False


def markdown(rows):
    d = pd.DataFrame(rows)
    L = ["| Store | Table | Key | First | Last | Rows / files |", "|---|---|---|---|---|---|"]
    for r in d.itertuples():
        L.append(f"| {r.store} | {r.table} | {r.key} | {r.first} | {r.last} | {r.rows:,} |")
    return "\n".join(L)


def run(log=print):
    rows = []
    for name, fn in (("questdb", questdb), ("fabric", fabric), ("caches", caches)):
        try:
            rows += fn()
        except Exception as e:                                 # noqa: BLE001
            log(f"  {name}: {type(e).__name__}: {e}")
    md = markdown(rows)
    md += "\n\ndata.binance.vision reachable: " + str(reachable()) + "\n"
    return md
