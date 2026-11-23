"""Per-symbol data for the 1-minute strategy factory, on one grid of minute buckets.

Bucket m covers [m * 60 s, (m + 1) * 60 s) UTC; its bar closes at T = (m + 1) * 60 s. Every loader returns a
frame indexed by m (int64) whose row m holds only information stamped before T:

    kl        Binance 1m klines: open, high, low, close, volume, tbv (taker-buy volume), count
    idx       index price 1m klines: close          prem  premium index 1m klines: close
    depth     bookDepth: n_bid1 / n_ask1 (notional within 1 %), last snapshot stamped < T (stale <= 2 min)
    metrics   oi, doi (5-minute change), row stamped X usable from X + 6 min (stale <= 10 min)
    cfd       cTrader CFD 10 s quotes -> mid_close (as-of T), mid_high / mid_low (10 s mids), spread_rel, ticks
    coll      collector bn_book_ticker 10 s quotes -> spread_rel (bar mean); bn_book_l5 -> l5_imb, micro_dev
    other     a second symbol's klines (ETHUSDT runs: BTCUSDT)

Reuse: archive download / parsing = binance_wide.archive (checksum-verified zips, each in its own folder),
Fabric reads = common.fabric (chunk cache, retries, one connection), collector 10 s quotes =
binance5m.bars.read_chunk ("q10", QuestDB / Fabric). Main-checkout caches are read first, never written
(paths.py). Read-only: SELECTs only. Archive tiers never read on or after the sealed forward window.
"""
import math
import re

import numpy as np
import pandas as pd

from . import paths as P
from . import registry as R

MIN_US = 60_000_000
ONBOARD = dict(XAUUSDT="2025-12-11", BTCUSDT="2019-09-08", ETHUSDT="2019-11-27")
KL_KINDS = dict(kl="klines", idx="indexPriceKlines", prem="premiumIndexKlines")
KL_COLS = ["open", "high", "low", "close", "volume", "tbv", "count"]


def grid(start, end):
    """Bucket ids from the start UTC day to the end UTC day, both inclusive."""
    a = pd.Timestamp(start).value // 1000 // MIN_US
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000 // MIN_US
    return np.arange(a, b, dtype="int64")


def bar_time(m):
    """Bar close times T for bucket ids."""
    return pd.to_datetime((np.asarray(m, dtype="int64") + 1) * MIN_US, unit="us", utc=True)


def _archive():
    from binance_wide import archive as A
    local = P.cache_dir() / "archive"
    A.RAW_DIR = local / "raw"          # downloads land in this checkout's cache, one folder per kind/symbol
    A.PARSED_DIR = local / "parsed"
    return A


def _fabric():
    from common import fabric as F
    F.CACHE_DIR = P.cache_dir() / "fabric"
    return F


# --- archive -----------------------------------------------------------------------------------------

def klines(sym, kind, start, end, download=True, log=None):
    """Parsed 1m klines for [start, end] UTC days; main-checkout cache, then local cache, then download."""
    A = _archive()
    start = max(pd.Timestamp(start), pd.Timestamp(ONBOARD.get(sym, start)))
    shared = P.shared_parsed_dirs()["bw"] / kind
    parts, missing = [], []
    for p in A.periods(start, end):
        name = sym + "-" + p + ".parquet"
        hit = next((d / name for d in (shared, A.PARSED_DIR / kind) if (d / name).exists()), None)
        if hit is not None:
            parts.append(pd.read_parquet(hit))
            continue
        if not download:
            missing.append(p)
            continue
        try:
            df = A.parse_klines(A._csv_bytes(A.fetch(kind, sym, p)))
        except A.ArchiveMissing:
            missing.append(p)
            continue
        out = A.PARSED_DIR / kind / name
        out.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(out, index=False)
        parts.append(df)
    if log and missing:
        log(f"  {sym} {kind}: {len(missing)} archive periods missing (first {missing[0]})")
    cols = ["open_us", "open", "high", "low", "close", "volume", "taker_buy_volume", "count"]
    if not parts:
        return pd.DataFrame(columns=cols)
    df = pd.concat(parts, ignore_index=True).drop_duplicates("open_us").sort_values("open_us")
    return df[cols]


def _days(m):
    t = bar_time(m).tz_localize(None) - pd.Timedelta(minutes=1)
    return pd.date_range(t[0].floor("D"), t[-1].floor("D"), freq="D").strftime("%Y-%m-%d")


def kline_frame(sym, kind, m, download=True, log=None):
    days = _days(m)
    df = klines(sym, kind, days[0], days[-1], download, log)
    if df.empty:
        return pd.DataFrame(np.nan, index=m, columns=KL_COLS)
    df = df.assign(m=df["open_us"] // MIN_US).set_index("m")
    df = df.rename(columns=dict(taker_buy_volume="tbv"))[KL_COLS]
    return df.reindex(m).astype(float)


def _daily(kind, sym, day, download):
    A = _archive()
    sh = P.shared_parsed_dirs()
    cands = [sh["bw"] / kind / f"{sym}-{day}.parquet", A.PARSED_DIR / kind / f"{sym}-{day}.parquet"]
    if kind == "metrics":
        cands.insert(1, sh["b1"] / f"{sym}-metrics-{day}.parquet")
    for c in cands:
        if c.exists():
            return pd.read_parquet(c)
    if not download:
        return None
    parser = A._parse_bookdepth if kind == "bookDepth" else A._parse_metrics
    try:
        df = parser(A._csv_bytes(A.fetch(kind, sym, day)))
    except A.ArchiveMissing:
        return None
    out = A.PARSED_DIR / kind / f"{sym}-{day}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def depth_from_snapshots(d, m):
    """bookDepth rows (t_us, pct, notional) -> n_bid1 / n_ask1 per bucket: last snapshot stamped inside the
    bucket (so before its close), carried forward at most 2 buckets."""
    out = pd.DataFrame(np.nan, index=m, columns=["n_bid1", "n_ask1"])
    if d is None or d.empty:
        return out
    d = d[d["pct"].isin([-1.0, 1.0])]
    w = d.pivot_table(index="t_us", columns="pct", values="notional", aggfunc="last")
    w.columns = ["n_bid1" if c < 0 else "n_ask1" for c in w.columns]
    for c in ("n_bid1", "n_ask1"):
        if c not in w:
            w[c] = np.nan
    w["m"] = w.index.to_numpy() // MIN_US
    w = w.groupby("m")[["n_bid1", "n_ask1"]].last()
    return w.reindex(m).ffill(limit=2)


def metrics_from_rows(d, m):
    """metrics rows (t_us, oi) -> oi, doi per bucket; row X usable from X + 6 min, carried forward <= 10."""
    out = pd.DataFrame(np.nan, index=m, columns=["oi", "doi"])
    if d is None or d.empty:
        return out
    d = d.sort_values("t_us").drop_duplicates("t_us").copy()
    gap = d["t_us"].diff()
    d["doi"] = d["oi"].diff().where(gap == 300 * 1_000_000)
    d["m"] = np.ceil((d["t_us"].to_numpy() + 360 * 1_000_000) / MIN_US).astype("int64") - 1
    d = d.groupby("m")[["oi", "doi"]].last()
    return d.reindex(m).ffill(limit=10)


def _daily_concat(kind, sym, m, download):
    parts = []
    for day in _days(m):
        if day < ONBOARD.get(sym, day):
            continue
        df = _daily(kind, sym, day, download)
        if df is not None and len(df):
            parts.append(df)
    return pd.concat(parts, ignore_index=True) if parts else None


def depth_frame(sym, m, download=True, log=None):
    return depth_from_snapshots(_daily_concat("bookDepth", sym, m, download), m)


def metrics_frame(sym, m, download=True, log=None):
    return metrics_from_rows(_daily_concat("metrics", sym, m, download), m)


# --- Fabric / QuestDB 10 s last values --------------------------------------------------------------------

def _route_days(m, source):
    F = _fabric()
    for d in _days(m):
        a = pd.Timestamp(d)
        yield a, a + pd.Timedelta(days=1), F.route(source, a)


def _qdb(sql):
    from leadlag.questdb import sql_csv
    return sql_csv(sql)


def _qt(t):
    return pd.Timestamp(t).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def cfd_tick_sql(a, b, broker="icmarketssc", symbol="XAUUSD"):
    """Fabric: per 10 s bucket and side, the last tick price and the tick count (market.ct_tick)."""
    F = _fabric()
    br, sy = F.symbol_literal(broker), F.symbol_literal(symbol)
    t0, t1 = F.ts_literal(a), F.ts_literal(b)
    k = f"DATEDIFF_BIG(second, {F.EPOCH_SQL}, ts) / 10"
    return (f"SELECT g.k, g.side, t.price, g.n FROM (SELECT {k} AS k, side, MAX(ts) AS lt, COUNT_BIG(*) AS n "
            f"FROM market.ct_tick WHERE broker = {br} AND symbol = {sy} AND ts >= {t0} AND ts < {t1} "
            f"GROUP BY {k}, side) g CROSS APPLY (SELECT TOP 1 x.price FROM market.ct_tick x WHERE x.broker = {br} "
            f"AND x.symbol = {sy} AND x.side = g.side AND x.ts = g.lt ORDER BY x.price) t ORDER BY g.k, g.side")


def quotes10_to_bars(q, m):
    """10 s rows (k = 10 s bucket id, bid, ask, n) -> per-minute CFD bar columns on grid m.

    Each side is carried forward at most 60 s (6 buckets): a market that stopped quoting has no mid."""
    cols = ["mid_close", "mid_high", "mid_low", "spread_rel", "ticks"]
    if q is None or q.empty:
        return pd.DataFrame(np.nan, index=m, columns=cols)
    k0, k1 = int(m[0]) * 6, int(m[-1]) * 6 + 6
    g = q.groupby("k")[["bid", "ask"]].last().reindex(np.arange(k0, k1)).ffill(limit=6)
    n = q.groupby("k")["n"].sum().reindex(np.arange(k0, k1)).fillna(0.0)
    ok = (g["bid"] > 0) & (g["ask"] >= g["bid"])
    mid = ((g["bid"] + g["ask"]) / 2).where(ok)
    rel = ((g["ask"] - g["bid"]) / mid).where(ok)
    f = pd.DataFrame(dict(mid=mid.to_numpy(), rel=rel.to_numpy(), n=n.to_numpy(), m=g.index.to_numpy() // 6))
    out = f.groupby("m").agg(mid_close=("mid", "last"), mid_high=("mid", "max"), mid_low=("mid", "min"),
                             spread_rel=("rel", "last"), ticks=("n", "sum"))
    return out.reindex(m)


def cfd_tick_frame(m, source=None, log=None):
    """XAUUSD icmarketssc CFD minute bars from market.ct_tick (Fabric; the table left QuestDB in P9)."""
    F = _fabric()
    parts = []
    for a, b, _ in _route_days(m, source):
        d = F.read_chunk(cfd_tick_sql(a, b), t1=b)
        if len(d):
            parts.append(d)
    if not parts:
        return quotes10_to_bars(None, m)
    d = pd.concat(parts, ignore_index=True)
    d["k"] = d["k"].astype("int64")
    w = d.pivot_table(index="k", columns="side", values="price", aggfunc="last")
    n = d.groupby("k")["n"].sum().reindex(w.index)
    q = pd.DataFrame(dict(k=w.index.to_numpy(), bid=w["bid"].to_numpy() if "bid" in w else np.nan,
                          ask=w["ask"].to_numpy() if "ask" in w else np.nan, n=n.to_numpy()))
    return quotes10_to_bars(q, m)


def ct_depth_sql_fabric(a, b, account, symbol_id):
    F = _fabric()
    acc, sid = F.symbol_literal(str(account)), F.symbol_literal(str(symbol_id))
    t0, t1 = F.ts_literal(a), F.ts_literal(b)
    k = f"DATEDIFF_BIG(second, {F.EPOCH_SQL}, ts) / 10"
    return (f"SELECT g.k, t.best_bid bid, t.best_ask ask, g.n FROM (SELECT {k} AS k, MAX(ts) AS lt, COUNT_BIG(*) AS n "
            f"FROM market.ct_depth WHERE account = {acc} AND symbol_id = {sid} AND ts >= {t0} AND ts < {t1} "
            f"GROUP BY {k}) g CROSS APPLY (SELECT TOP 1 x.best_bid, x.best_ask FROM market.ct_depth x WHERE "
            f"x.account = {acc} AND x.symbol_id = {sid} AND x.ts = g.lt ORDER BY x.event_seq DESC) t ORDER BY g.k")


def ct_depth_sql_qdb(a, b, account, symbol_id):
    return ("SELECT ts, last(best_bid) bid, last(best_ask) ask, count() n FROM ct_depth WHERE account = "
            + F_str(account) + " AND symbol_id = " + F_str(symbol_id) + " AND ts >= " + F_str(_qt(a))
            + " AND ts < " + F_str(_qt(b)) + " SAMPLE BY 10s ALIGN TO CALENDAR")


_LIT = re.compile(r"^[A-Za-z0-9_.:\- ]+$")


def F_str(x):
    """A QuestDB string literal for a checked symbol / id / ISO timestamp."""
    s = str(x)
    if not _LIT.match(s):
        raise ValueError("unsafe literal " + repr(s))
    return "'" + s + "'"


def _k10_from_qdb(d):
    ts = pd.to_datetime(d.pop("ts"), utc=True)
    d.insert(0, "k", ((ts - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=10)).astype("int64"))
    return d


def cfd_depth_frame(m, account=48664595, symbol_id=10026, source=None, log=None):
    """BTCUSD (cfd_depth tier) minute bars from ct_depth best bid / ask (price ints / 1e5)."""
    F = _fabric()
    parts = []
    for a, b, src in _route_days(m, source):
        for s in ([src, F.other(src)] if F.check_source(source) == "auto" else [src]):
            try:
                if s == "fabric":
                    d = F.read_chunk(ct_depth_sql_fabric(a, b, account, symbol_id), t1=b)
                else:
                    d = _k10_from_qdb(_qdb(ct_depth_sql_qdb(a, b, account, symbol_id)))
            except Exception as e:                 # noqa: BLE001  (a missing day is a coverage fact)
                if log:
                    log(f"  ct_depth {a.date()} from {s}: {type(e).__name__}")
                continue
            if len(d):
                parts.append(d)
                break
    if not parts:
        return quotes10_to_bars(None, m)
    d = pd.concat(parts, ignore_index=True)
    d["k"] = d["k"].astype("int64")
    for c in ("bid", "ask"):
        d[c] = pd.to_numeric(d[c], errors="coerce") / 1e5
    return quotes10_to_bars(d, m)


def l5_sql_qdb(sym, a, b):
    return ("SELECT ts, last(bid_qty_sum_5) bq, last(ask_qty_sum_5) aq, last(bid_px_1) b1, last(ask_px_1) a1, "
            "last(microprice) mp FROM bn_book_l5 WHERE symbol = " + F_str(sym) + " AND ts >= " + F_str(_qt(a))
            + " AND ts < " + F_str(_qt(b)) + " SAMPLE BY 1m ALIGN TO CALENDAR")


def l5_sql_fabric(sym, a, b):
    F = _fabric()
    s, t0, t1 = F.symbol_literal(sym), F.ts_literal(a), F.ts_literal(b)
    k = f"DATEDIFF_BIG(second, {F.EPOCH_SQL}, ts) / 60"
    return (f"SELECT g.k, t.bid_qty_sum_5 bq, t.ask_qty_sum_5 aq, t.bid_px_1 b1, t.ask_px_1 a1, t.microprice mp "
            f"FROM (SELECT {k} AS k, MAX(ts) AS lt FROM market.bn_book_l5 WHERE symbol = {s} AND ts >= {t0} "
            f"AND ts < {t1} GROUP BY {k}) g CROSS APPLY (SELECT TOP 1 x.bid_qty_sum_5, x.ask_qty_sum_5, x.bid_px_1, "
            f"x.ask_px_1, x.microprice FROM market.bn_book_l5 x WHERE x.symbol = {s} AND x.ts = g.lt "
            f"ORDER BY x.final_update_id DESC) t ORDER BY g.k")


def collector_bars(q, l5, m):
    """q: 10 s quotes (k, bid, ask, n); l5: per-minute last book row (m, bq, aq, b1, a1, mp) -> grid m."""
    out = pd.DataFrame(np.nan, index=m, columns=["spread_rel", "l5_imb", "micro_dev", "quotes"])
    if q is not None and len(q):
        q = q.drop_duplicates("k")
        q = q[(q["bid"] > 0) & (q["ask"] >= q["bid"])].copy()
        q["rel"] = (q["ask"] - q["bid"]) / ((q["ask"] + q["bid"]) / 2)
        q["m"] = q["k"] // 6                     # k = 10 s bucket id
        g = q.groupby("m").agg(spread_rel=("rel", "mean"), quotes=("n", "sum")).reindex(m)
        out["spread_rel"] = g["spread_rel"].to_numpy()
        out["quotes"] = g["quotes"].to_numpy()
    if l5 is not None and len(l5):
        l5 = l5.drop_duplicates("m").set_index("m").astype(float)
        tot = l5["bq"] + l5["aq"]
        spr = l5["a1"] - l5["b1"]
        out["l5_imb"] = ((l5["bq"] - l5["aq"]) / tot).where(tot > 0).reindex(m).to_numpy()
        out["micro_dev"] = ((l5["mp"] - (l5["a1"] + l5["b1"]) / 2) / spr).where(spr > 0).reindex(m).to_numpy()
    return out


def collector_frame(sym, m, source=None, log=None):
    """Collector tier: spread_rel (mean of 10 s last-quote relative spreads in the bar), l5_imb, micro_dev."""
    from binance5m import bars as B5
    F = _fabric()
    q_parts, l_parts = [], []
    for a, b, src in _route_days(m, source):
        for s in ([src, F.other(src)] if F.check_source(source) == "auto" else [src]):
            try:
                q = B5.read_chunk("q10", sym, a, b, s)
                if s == "fabric":
                    l5 = F.read_chunk(l5_sql_fabric(sym, a, b), t1=b)
                    if len(l5):
                        l5["m"] = l5.pop("k").astype("int64")
                else:
                    l5 = _qdb(l5_sql_qdb(sym, a, b))
                    if len(l5):
                        ts = pd.to_datetime(l5.pop("ts"), utc=True)
                        l5["m"] = ((ts - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(minutes=1)).astype("int64")
            except Exception as e:                 # noqa: BLE001
                if log:
                    log(f"  collector {sym} {a.date()} from {s}: {type(e).__name__}")
                continue
            if len(q):
                q_parts.append(q[["k", "bid", "ask", "n"]].assign(k=lambda x: x["k"] // 10))
                if len(l5):
                    l_parts.append(l5)
                break
    q = pd.concat(q_parts, ignore_index=True) if q_parts else None
    l5 = pd.concat(l_parts, ignore_index=True) if l_parts else None
    return collector_bars(q, l5, m)


# --- everything for one symbol --------------------------------------------------------------------------

def tiers_needed(symbol):
    return sorted(set(h.tier for h in R.hypotheses(symbol)) | set(["archive"]))


def load_all(symbol, start, end, source=None, download=True, log=print, late_start="2026-11-20", late_end=None):
    """All inputs of the symbol on one minute grid [start, end] (UTC days, inclusive).

    Archive and cfd_tick tiers are clamped to the end of the registered test window (the forward window is
    sealed for them). The collector and cfd_depth tiers exist only from 2026-11-20: they are read on their own
    grid [late_start, late_end (default: yesterday)] under the key "late" (with their own klines for targets).
    """
    say = log or (lambda *a: None)
    end = min(pd.Timestamp(end), pd.Timestamp(R.SPLIT["test"][1]))
    m = grid(start, end)
    out = dict(symbol=symbol, m=m)
    say(f"  {symbol}: {len(m)} minute buckets {pd.Timestamp(start).date()} .. {end.date()}")
    for key, kind in KL_KINDS.items():
        out[key] = kline_frame(symbol, kind, m, download, log)
    need = tiers_needed(symbol)
    if "archive_depth" in need:
        out["depth"] = depth_frame(symbol, m, download, log)
    if "archive_metrics" in need:
        out["metrics"] = metrics_frame(symbol, m, download, log)
    if "cfd_tick" in need:
        out["cfd"] = cfd_tick_frame(m, source, log)
    if symbol == "ETHUSDT":
        out["other"] = kline_frame("BTCUSDT", "klines", m, download, log)
    if late_end is None:
        late_end = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("D") - pd.Timedelta(days=1)
    if pd.Timestamp(late_end) >= pd.Timestamp(late_start):
        lm = grid(late_start, late_end)
        late = dict(m=lm, kl=kline_frame(symbol, "klines", lm, download, log),
                    coll=collector_frame(symbol, lm, source, log))
        if "cfd_depth" in need:
            late["cfd"] = cfd_depth_frame(lm, source=source, log=log)
        if symbol == "ETHUSDT":
            late["other"] = kline_frame("BTCUSDT", "klines", lm, download, log)
        out["late"] = late
    return out


def binance_spread_bp(sources):
    """Median relative quoted spread (bp) of the collected bn_book_ticker; NaN if nothing collected."""
    late = sources.get("late") or dict()
    c = late.get("coll")
    if c is None or c["spread_rel"].notna().sum() == 0:
        return float("nan")
    return float(np.nanmedian(c["spread_rel"].to_numpy()) * 1e4)


def one_tick_bp(symbol, price):
    return float(R.BINANCE_TICK[symbol] / price * 1e4) if price and math.isfinite(price) else float("nan")
