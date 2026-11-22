"""5-minute UTC bars per Binance symbol from our own collector's tables.

Heavy aggregation runs in SQL (QuestDB SAMPLE BY, Fabric GROUP BY on DATEDIFF_BIG buckets); only
bucketed rows come back to Python, never raw ticks:

    q10     bn_book_ticker per 10 s: last bid / ask (highest update_id at the newest ts on Fabric,
            QuestDB last()), update count
    trd     bn_agg_trade per 5 min: trades, fills, qty, aggressor-buy qty (is_buyer_maker = false),
            notional, large-trade buy / sell qty (notional >= hypotheses.LARGE_NOTIONAL)
    lvl     bn_agg_trade per 5 min x price level (price floored to hypotheses.PRICE_QUANTUM): qty
    book    bn_book_l5 per 5 min: mean (bid_qty_sum_5 - ask_qty_sum_5) / (sum of both), change rows
    mark    bn_mark_price per 5 min: mean mark, index, funding rate

Bars mirror the cTrader metrics_5m construction (webapp/export_flat.slot_metrics), which works on
10 s buckets: mid open / high / low / close, mean spread and relative spread, annualised realised
volatility and lag-1 autocorrelation of the 10 s mid log returns, all from the 10 s last quotes.
Trade columns use the real aggressor side (no tick rule). Volume-at-price (webapp/analytics
.volume_at_price semantics: 60 bins over the window's own range, POC = busiest bin's midpoint,
70% value area grown greedily from it) is built from real traded quantity per price level for the
60 / 120 / 240 min windows ending at each bar, and once from 10 s mids weighted by update count
(240 min; the live ax5m-bn construction). A window that starts before the symbol's first loaded
bar gives NaN, as the bot does when the VAP coverage is below 1.

Sources: `source="questdb" | "fabric" | "auto"` (default env AXIOMA_RESEARCH_SOURCE, else auto).
The range is read in UTC-day chunks; auto routes a chunk by common.fabric.route (Fabric when it
starts more than 44 h ago) and, when the routed source covers the chunk only partly (or not at
all), reads the other source too. `merge_sources` then keeps, per 5-minute slot, the one source
with more book-ticker updates plus trades (ties: QuestDB), so a slot is never counted twice and
never assembled from two half-slots. Read-only: only SELECTs are issued.
"""
import math

import numpy as np
import pandas as pd

from common import fabric as F

from .hypotheses import LARGE_NOTIONAL, PRICE_QUANTUM, SYMBOLS, TF_BN5M, VENUE

SLOT_S = 300
BUCKET_S = 10
BUCKETS_PER_SLOT = SLOT_S // BUCKET_S
SECONDS_PER_YEAR = 365 * 24 * 3600          # webapp/analytics.SECONDS_PER_YEAR
VAP_BINS = 60                                # webapp/analytics.VAP_BINS
VALUE_AREA_SHARE = 0.70                      # webapp/analytics.VALUE_AREA_SHARE
QUOTE_VAP_WINDOW = 240
SOURCE_PRIORITY = {"questdb": 0, "fabric": 1}   # tie-break in merge_sources: lower wins
KINDS = ("q10", "trd", "lvl", "book", "mark")
COLUMNS = {
    "q10": ["k", "bid", "ask", "n"],
    "trd": ["k", "n", "fills", "qty", "buy_qty", "notional", "large_buy", "large_sell"],
    "lvl": ["k", "lvl", "qty"],
    "book": ["k", "imb", "n"],
    "mark": ["k", "mark", "idx", "funding", "n"],
}


# --- SQL -------------------------------------------------------------------------------------

def _qt(t):
    return pd.Timestamp(t).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def questdb_sql(kind, symbol, a, b):
    """One QuestDB query for [a, b): bucket start `ts` (ISO) plus the aggregates of COLUMNS[kind]."""
    F.symbol_literal(symbol)
    where = f"symbol = '{symbol}' AND ts >= '{_qt(a)}' AND ts < '{_qt(b)}'"
    large, q = LARGE_NOTIONAL[symbol], PRICE_QUANTUM[symbol]
    if kind == "q10":
        return (f"SELECT ts, last(bid_px) bid, last(ask_px) ask, count() n FROM bn_book_ticker WHERE {where} "
                f"SAMPLE BY {BUCKET_S}s ALIGN TO CALENDAR")
    if kind == "trd":
        return ("SELECT ts, count() n, sum(last_trade_id - first_trade_id + 1) fills, sum(qty) qty, "
                "sum(CASE WHEN is_buyer_maker THEN 0.0 ELSE qty END) buy_qty, sum(price * qty) notional, "
                f"sum(CASE WHEN price * qty >= {large!r} AND NOT is_buyer_maker THEN qty ELSE 0.0 END) large_buy, "
                f"sum(CASE WHEN price * qty >= {large!r} AND is_buyer_maker THEN qty ELSE 0.0 END) large_sell "
                f"FROM bn_agg_trade WHERE {where} SAMPLE BY {SLOT_S}s ALIGN TO CALENDAR")
    if kind == "lvl":
        return (f"SELECT ts, floor(price / {q!r}) lvl, sum(qty) qty FROM bn_agg_trade WHERE {where} "
                f"SAMPLE BY {SLOT_S}s ALIGN TO CALENDAR")
    if kind == "book":
        return ("SELECT ts, avg((bid_qty_sum_5 - ask_qty_sum_5) / (bid_qty_sum_5 + ask_qty_sum_5)) imb, count() n "
                f"FROM bn_book_l5 WHERE {where} AND bid_qty_sum_5 + ask_qty_sum_5 > 0 "
                f"SAMPLE BY {SLOT_S}s ALIGN TO CALENDAR")
    if kind == "mark":
        return ("SELECT ts, avg(mark_px) mark, avg(index_px) idx, avg(funding_rate) funding, count() n "
                f"FROM bn_mark_price WHERE {where} SAMPLE BY {SLOT_S}s ALIGN TO CALENDAR")
    raise ValueError(kind)


def fabric_sql(kind, symbol, a, b):
    """The same aggregate on Fabric market.bn_*: integer bucket index `k` (epoch s // width)."""
    sym = F.symbol_literal(symbol)
    t0, t1 = F.ts_literal(a), F.ts_literal(b)
    where = f"symbol = {sym} AND ts >= {t0} AND ts < {t1}"
    large, q = LARGE_NOTIONAL[symbol], PRICE_QUANTUM[symbol]

    def k(width):
        return f"DATEDIFF_BIG(second, {F.EPOCH_SQL}, ts) / {width}"
    if kind == "q10":
        # per bucket the newest ts, then the book at that ts (highest update_id): webapp/binance_source pattern
        return (f"SELECT g.k, t.bid_px bid, t.ask_px ask, g.n FROM (SELECT {k(BUCKET_S)} AS k, MAX(ts) AS lt, "
                f"COUNT_BIG(*) AS n FROM market.bn_book_ticker WHERE {where} GROUP BY {k(BUCKET_S)}) g "
                f"CROSS APPLY (SELECT TOP 1 bid_px, ask_px FROM market.bn_book_ticker x WHERE x.symbol = {sym} "
                f"AND x.ts = g.lt AND x.ts >= {t0} AND x.ts < {t1} ORDER BY x.update_id DESC) t ORDER BY g.k")
    if kind == "trd":
        return (f"SELECT {k(SLOT_S)} AS k, COUNT_BIG(*) n, SUM(last_trade_id - first_trade_id + 1) fills, "
                "SUM(qty) qty, SUM(CASE WHEN is_buyer_maker = 1 THEN 0.0 ELSE qty END) buy_qty, "
                "SUM(price * qty) notional, "
                f"SUM(CASE WHEN price * qty >= {large!r} AND is_buyer_maker = 0 THEN qty ELSE 0.0 END) large_buy, "
                f"SUM(CASE WHEN price * qty >= {large!r} AND is_buyer_maker = 1 THEN qty ELSE 0.0 END) large_sell "
                f"FROM market.bn_agg_trade WHERE {where} GROUP BY {k(SLOT_S)} ORDER BY k")
    if kind == "lvl":
        return (f"SELECT {k(SLOT_S)} AS k, FLOOR(price / {q!r}) lvl, SUM(qty) qty FROM market.bn_agg_trade "
                f"WHERE {where} GROUP BY {k(SLOT_S)}, FLOOR(price / {q!r}) ORDER BY k, lvl")
    if kind == "book":
        return (f"SELECT {k(SLOT_S)} AS k, AVG((bid_qty_sum_5 - ask_qty_sum_5) / (bid_qty_sum_5 + ask_qty_sum_5)) imb, "
                f"COUNT_BIG(*) n FROM market.bn_book_l5 WHERE {where} AND bid_qty_sum_5 + ask_qty_sum_5 > 0 "
                f"GROUP BY {k(SLOT_S)} ORDER BY k")
    if kind == "mark":
        return (f"SELECT {k(SLOT_S)} AS k, AVG(mark_px) mark, AVG(index_px) idx, AVG(funding_rate) funding, "
                f"COUNT_BIG(*) n FROM market.bn_mark_price WHERE {where} GROUP BY {k(SLOT_S)} ORDER BY k")
    raise ValueError(kind)


# --- reading ---------------------------------------------------------------------------------

def _empty(kind):
    d = pd.DataFrame({c: pd.Series(dtype="float64") for c in COLUMNS[kind] + ["slot"]})
    return d.astype({"k": "int64", "slot": "int64"})


def _normalise(kind, d, src):
    """Common layout: `k` = bucket start in epoch seconds (int64), COLUMNS[kind], `slot` (5 min)."""
    cols = COLUMNS[kind]
    if d is None or d.empty:
        return _empty(kind)
    d = d.copy()
    if src == "questdb":
        ts = pd.to_datetime(d.pop("ts"), utc=True)
        d.insert(0, "k", ((ts - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)).astype("int64"))
    else:
        width = BUCKET_S if kind == "q10" else SLOT_S
        d["k"] = d["k"].astype("int64") * width
    d = d[cols].copy()
    for c in cols[1:]:
        d[c] = pd.to_numeric(d[c], errors="coerce").astype("float64")
    d["slot"] = d["k"] // SLOT_S * SLOT_S
    return d


def read_chunk(kind, symbol, a, b, src, qdb_reader=None, fabric_reader=None):
    """One kind, one symbol, one chunk, one source -> normalised frame. Readers are injectable (tests)."""
    if src == "questdb":
        if qdb_reader is None:
            from leadlag.questdb import sql_csv as qdb_reader
        F.stats["questdb_chunks"] += 1
        return _normalise(kind, qdb_reader(questdb_sql(kind, symbol, a, b)), src)
    if fabric_reader is None:
        return _normalise(kind, F.read_chunk(fabric_sql(kind, symbol, a, b), t1=b), src)
    return _normalise(kind, fabric_reader(fabric_sql(kind, symbol, a, b)), src)


def _covers(frames, a):
    """True if the chunk's book-ticker buckets start within one slot of the chunk start."""
    q = frames["q10"]
    return len(q) > 0 and q["k"].min() < pd.Timestamp(a).tz_localize("UTC").timestamp() + SLOT_S


def load_symbol(symbol, start, end, source=None, chunk="1D", log=None, qdb_reader=None, fabric_reader=None):
    """All five frames of one symbol for [start, end) (naive UTC), read per UTC day, merged per slot."""
    source = F.check_source(source)
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    reads = []
    for day in pd.date_range(start.floor("D"), end, freq=chunk, inclusive="left"):
        a, b = max(day, start), min(day + pd.Timedelta(chunk), end)
        if a >= b:
            continue
        first = F.route(source, a)
        order = [first] + ([F.other(first)] if source == "auto" else [])
        for src in order:
            try:
                fr = {kind: read_chunk(kind, symbol, a, b, src, qdb_reader, fabric_reader) for kind in KINDS}
            except Exception as e:                    # noqa: BLE001
                if source != "auto":
                    raise
                if log:
                    log(f"  {symbol} {a} from {src} failed ({type(e).__name__}); trying the other source")
                continue
            reads.append((src, fr))
            if _covers(fr, a):
                break
    return merge_sources(reads)


def merge_sources(reads):
    """[(source, frames)] -> frames with one source per 5-minute slot (no duplicates, no half slots).

    A slot's score is its book-ticker update count plus its trade count in that source; the
    highest score wins, ties go to SOURCE_PRIORITY. Every kind of that slot then comes from the
    winning source only, and each frame gets a `source` column."""
    if not reads:
        return {kind: _empty(kind).assign(source=pd.Series(dtype=object)) for kind in KINDS}
    score = []
    for src, fr in reads:
        s = fr["q10"].groupby("slot")["n"].sum().add(fr["trd"].groupby("slot")["n"].sum(), fill_value=0)
        score.append(pd.DataFrame({"slot": s.index.to_numpy(dtype="int64"), "score": s.to_numpy(),
                                   "source": src, "prio": SOURCE_PRIORITY.get(src, 9)}))
    score = pd.concat(score, ignore_index=True)
    best = (score.sort_values(["slot", "score", "prio"], ascending=[True, False, True], kind="stable")
            .drop_duplicates("slot", keep="first")[["slot", "source"]])
    out = {}
    for kind in KINDS:
        d = pd.concat([fr[kind].assign(source=src) for src, fr in reads], ignore_index=True)
        d = d.merge(best, on=["slot", "source"], how="inner")
        key = ["k", "lvl"] if kind == "lvl" else ["k"]
        out[kind] = d.sort_values(key, kind="stable").drop_duplicates(key, keep="first").reset_index(drop=True)
    return out


# --- volume at price ------------------------------------------------------------------------

def profile(prices, weights, bins=VAP_BINS):
    """(poc, va_low, va_high, total) with webapp/analytics.volume_at_price + value_area semantics."""
    prices = np.asarray(prices, dtype=float)
    weights = np.clip(np.nan_to_num(np.asarray(weights, dtype=float)), 0.0, None)
    if len(prices) == 0:
        return (np.nan, np.nan, np.nan, 0.0)
    lo, hi = float(prices.min()), float(prices.max())
    width = hi - lo
    total = float(weights.sum())
    if width <= 0:                                   # one level: poc = value area = that price
        return (lo, lo, lo, total)
    step = width / bins
    idx = np.minimum(((prices - lo) / step).astype(np.int64), bins - 1)
    vol = np.bincount(idx, weights=weights, minlength=bins)
    poc_i = int(np.argmax(vol))                      # first maximum, like max(range(n), key=...)
    poc = lo + (poc_i + 0.5) * step
    if not total > 0:
        return (poc, np.nan, np.nan, total)
    lo_i = hi_i = poc_i
    acc = float(vol[poc_i])
    target = VALUE_AREA_SHARE * total
    while acc < target and (lo_i > 0 or hi_i < bins - 1):
        down = float(vol[lo_i - 1]) if lo_i > 0 else -1.0
        up = float(vol[hi_i + 1]) if hi_i < bins - 1 else -1.0
        if up >= down:
            hi_i += 1
            acc += up
        else:
            lo_i -= 1
            acc += down
    return (poc, lo + (lo_i + 0.5) * step, lo + (hi_i + 0.5) * step, total)


def rolling_vap(slot_of_point, prices, weights, slot_starts, window_min, data_start):
    """VAP of the points in [slot_end - window, slot_end) for every slot (slot_end = start + 5 min).

    Point-in-time: a bar's profile uses only points of slots that ended by its slot_end. NaN when
    the window starts before `data_start` (the symbol's first loaded slot), as the bot does for a
    VAP whose coverage is below 1, and when the window holds no point."""
    slot_of_point = np.asarray(slot_of_point, dtype="int64")
    order = np.argsort(slot_of_point, kind="stable")
    sp = slot_of_point[order]
    px = np.asarray(prices, float)[order]
    w = np.asarray(weights, float)[order]
    span = int(window_min) * 60
    out = np.full((len(slot_starts), 4), np.nan)
    for i, s0 in enumerate(np.asarray(slot_starts, dtype="int64")):
        end = s0 + SLOT_S
        lo_t = end - span
        if lo_t < data_start:
            continue
        a, b = np.searchsorted(sp, lo_t, "left"), np.searchsorted(sp, end, "left")
        if b > a:
            out[i] = profile(px[a:b], w[a:b])
    return out


# --- bars ------------------------------------------------------------------------------------

def _quote_bars(q):
    """Per slot from the 10 s last quotes, as export_flat.slot_metrics does on 10 s buckets."""
    q = q[(q["bid"] > 0) & (q["ask"] > 0)].sort_values("k").copy()
    q["mid"] = (q["bid"] + q["ask"]) / 2
    q["spread"] = q["ask"] - q["bid"]
    q["rel"] = q["spread"] / q["mid"]
    slot = q["slot"].to_numpy()
    lm = np.log(q["mid"].to_numpy())
    same = np.r_[False, slot[1:] == slot[:-1]]
    q["r"] = np.where(same, lm - np.r_[np.nan, lm[:-1]], np.nan)
    g = q.groupby("slot", sort=True)
    bars = pd.DataFrame({
        "events": g["n"].sum(), "book_buckets": g.size(),
        "mid_open": g["mid"].first(), "mid_high": g["mid"].max(), "mid_low": g["mid"].min(),
        "mid_close": g["mid"].last(), "mid_mean": g["mid"].mean(),
        "spread_mean": g["spread"].mean(), "spread_median": g["spread"].median(),
        "rel_spread_mean": g["rel"].mean(),
    })
    rs = q.dropna(subset=["r"]).copy()
    gr = rs.groupby("slot")["r"]
    # realised volatility: sample sd of the slot's 10 s log returns, annualised, in percent
    bars["realised_vol_pct"] = gr.std(ddof=1) * math.sqrt(SECONDS_PER_YEAR / BUCKET_S) * 100
    # lag-1 autocorrelation (analytics.autocorrelation): demeaned d, sum d_t d_t+1 / sum d_t^2
    rs["d"] = rs["r"] - gr.transform("mean")
    rslot, d = rs["slot"].to_numpy(), rs["d"].to_numpy()
    nxt = np.r_[rslot[1:] == rslot[:-1], False]
    rs["dd"] = np.where(nxt, d * np.r_[d[1:], np.nan], 0.0)
    num = rs.groupby("slot")["dd"].sum()
    den = (rs["d"] ** 2).groupby(rs["slot"]).sum()
    bars["acf_lag1"] = (num / den.where(den > 0)).where(gr.size() >= 2)
    bars["log_return"] = np.log(bars["mid_close"] / bars["mid_open"])
    bars["coverage"] = bars["book_buckets"] / BUCKETS_PER_SLOT
    return bars


def _trade_bars(t):
    """Per slot from the real trades: counts, quantities, aggressor-signed flow, VWAP, large trades."""
    t = t.groupby("slot").sum(numeric_only=True)
    out = pd.DataFrame(index=t.index)
    out["trades"] = t["n"]
    out["fills"] = t["fills"]
    out["qty"] = t["qty"]
    out["buy_qty"] = t["buy_qty"]
    out["sell_qty"] = t["qty"] - t["buy_qty"]
    out["signed_qty"] = out["buy_qty"] - out["sell_qty"]
    q = t["qty"].where(t["qty"] > 0)
    out["flow_imbalance"] = out["signed_qty"] / q            # (buy - sell) / (buy + sell), taker side
    out["vwap"] = t["notional"] / q
    out["large_qty"] = t["large_buy"] + t["large_sell"]
    out["large_flow"] = (t["large_buy"] - t["large_sell"]) / q
    out["large_share"] = out["large_qty"] / q
    return out


VAP_FIELDS = ("poc", "va_low", "va_high", "volume")


def build_bars(frames, symbol, data_start=None):
    """One row per 5-minute slot that has a row in any frame (pipeline.clean.clean_metrics fills the
    grid later). metrics_5m-like columns (slot_start / slot_end labels, has_data, mid OHLC, spread,
    realised vol, acf, flow / book imbalance, vap_*) plus the Binance-only ones."""
    q, t, lv, bk, mk = (frames[k] for k in KINDS)
    slots = sorted(set(q["slot"]).union(t["slot"], bk["slot"], mk["slot"]))
    if not slots:
        return pd.DataFrame()
    bars = pd.DataFrame(index=pd.Index(np.asarray(slots, dtype="int64"), name="slot"))
    bars = bars.join(_quote_bars(q)).join(_trade_bars(t))
    for c in ("events", "trades", "qty", "book_buckets", "coverage"):
        bars[c] = bars[c].fillna(0.0)
    bars = bars.join(bk.groupby("slot").agg(book_imbalance=("imb", "mean"), book_rows=("n", "sum")))
    bars = bars.join(mk.groupby("slot").agg(mark_mean=("mark", "mean"), index_mean=("idx", "mean"),
                                            funding_rate=("funding", "mean")))
    bars["mark_basis_bp"] = (bars["mid_mean"] / bars["mark_mean"] - 1) * 1e4
    bars["index_premium_bp"] = (bars["mid_mean"] / bars["index_mean"] - 1) * 1e4
    bars["spread_bp"] = bars["rel_spread_mean"] * 1e4
    bars["has_data"] = (bars["events"] > 0) & bars["mid_close"].notna()

    starts = bars.index.to_numpy(dtype="int64")
    ds = int(starts[0] if data_start is None else data_start)
    for w in TF_BN5M.poc_windows:
        if len(lv):
            px = (lv["lvl"].to_numpy() + 0.5) * PRICE_QUANTUM[symbol]       # level midpoint
            v = rolling_vap(lv["slot"].to_numpy(), px, lv["qty"].to_numpy(), starts, w, ds)
        else:
            v = np.full((len(starts), 4), np.nan)
        for j, c in enumerate(VAP_FIELDS):
            bars[f"vap_{w}m_{c}"] = v[:, j]
    qv = q[(q["bid"] > 0) & (q["ask"] > 0)]
    if len(qv):
        v = rolling_vap(qv["slot"].to_numpy(), ((qv["bid"] + qv["ask"]) / 2).to_numpy(), qv["n"].to_numpy(),
                        starts, QUOTE_VAP_WINDOW, ds)
    else:
        v = np.full((len(starts), 4), np.nan)
    for j, c in enumerate(VAP_FIELDS):
        bars[f"vap_q{QUOTE_VAP_WINDOW}m_{c}"] = v[:, j]

    tagged = [frames[k][["slot", "source"]] for k in KINDS if "source" in frames[k]]
    bars = bars.reset_index()
    if tagged:
        src = pd.concat(tagged, ignore_index=True).drop_duplicates("slot")
        bars = bars.merge(src, on="slot", how="left")
    bars["slot_start"] = pd.to_datetime(bars["slot"], unit="s", utc=True)
    bars["slot_end"] = bars["slot_start"] + pd.Timedelta(seconds=SLOT_S)
    bars["ctid_trader_account"] = VENUE
    bars["symbol_id"] = symbol
    bars["symbol_name"] = symbol
    bars["standardized_name"] = symbol
    bars["broker"] = "binance"
    bars["asset_class"] = "crypto" if symbol in ("BTCUSDT", "ETHUSDT") else "metal"
    return bars.drop(columns=["slot"])


def load_bars(start, end, symbols=SYMBOLS, source=None, log=print, **kw):
    """Bars of every symbol for [start, end) (naive UTC) on one frame (no grid filling yet)."""
    parts = []
    for sym in symbols:
        b = build_bars(load_symbol(sym, start, end, source=source, log=log, **kw), sym)
        if log:
            n = int(b["has_data"].sum()) if len(b) else 0
            srcs = b["source"].value_counts().to_dict() if len(b) and "source" in b else {}
            log(f"  {sym}: {n} bars with data, slots by source {srcs}")
        if len(b):
            parts.append(b)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
