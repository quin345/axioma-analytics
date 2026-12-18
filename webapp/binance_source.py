"""Binance USD-M futures market data for the webapp (QuestDB `bn_*` live, Fabric `market.bn_*` history).

The Binance collector (binance_collector/, dataplane qdb-writer + fabric-shipper) lands four tables the terminal
uses, keyed on the exchange symbol (`BTCUSDT`) and stamped with exchange time `ts`. Prices are plain decimals - no
PRICE_SCALE:

  bn_book_ticker  top of book (bid/ask px + qty, update_id)  -> series, kpis, spread, volatility, acf, impact,
                                                                tick gaps, activity, the quote side of /api/ticks
  bn_book_l5      five levels per side                      -> book
  bn_agg_trade    aggregated trades with `is_buyer_maker`   -> order flow (real signed quantity), trade ticks,
                                                                volume-at-price (real traded quantity)
  bn_mark_price   mark / index / funding rate               -> the comparison panel's funding read-out

Routing (DATA_PLATFORM.md P7d, the same horizon as webapp/depth_source.py): QuestDB keeps 23 h (hourly partitions,
TTL), Fabric keeps everything shipped. A requested range is split at the instrument's oldest QuestDB row (ceiled to
the hour, so a bucket is normally served by one store): the part before comes from Fabric, the rest from QuestDB.
Every query aggregates server-side (QuestDB SAMPLE BY / window functions, Fabric GROUP BY / ROW_NUMBER) and is
bounded by the requested window, so no raw tick stream is ever pulled for a long range. Results are cached per
process: live (QuestDB) pieces for a few seconds - which also lets the five panels built on one series share one
scan - and Fabric pieces (immutable history) for minutes.

Degradation: Fabric unconfigured or failing -> the QuestDB part is still served and the route says so in the
`X-Binance-Source` / `X-Binance-Note` headers; when nothing is left the route answers `{"na": "..."}` (HTTP 200),
which the terminal renders as an "n/a for Binance" state. QuestDB failing -> the whole range is read from Fabric.

Instrument identity: broker `binance`, account `usdm`, symbol id = the exchange symbol. A whitelist (SYMBOLS) is
the only way a symbol reaches SQL text, so nothing user-typed is interpolated.
"""
import logging
import math
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import analytics
import depth_source

log = logging.getLogger(__name__)

BROKER = "binance"
ACCOUNT = "usdm"
VENUE_LABEL = "Binance USD-M"
QUESTDB_HORIZON_HOURS = depth_source.QUESTDB_HORIZON_HOURS
# How far back the window anchor and the latest-book lookups search (as queries.ANCHOR_LOOKBACK).
ANCHOR_LOOKBACK = timedelta(days=30)
QDB_TIMEOUT_S = 15.0
FABRIC_TIMEOUT_S = 40.0          # nginx gives up at 120 s; a cold Fabric scan of one day is {5-10 s
LIVE_TTL_S = 3.0                 # QuestDB pieces: the terminal polls the series every 5 s
ANCHOR_TTL_S = 2.0
FABRIC_TTL_S = 600.0             # Fabric pieces are history: they do not change
FIRST_TTL_S = 300.0              # the oldest QuestDB row moves once an hour (TTL drop)
LISTING_TTL_S = 30.0
CACHE_MAX = 512
BOOK_LEVELS = 5
BOOK_SAMPLES = 90            # book snapshots averaged for the depth imbalance

# The instruments. `historical` ones are no longer collected (XAGUSDT / PAXGUSDT stopped 2026-11-21): their
# history is in Fabric (and in QuestDB until its 23 h TTL drops it); they are listed, marked historical.
SYMBOLS = {
    "BTCUSDT": {"assetClass": "Crypto", "historical": False},
    "ETHUSDT": {"assetClass": "Crypto", "historical": False},
    "XAUUSDT": {"assetClass": "Commodities", "historical": False},
    "XAUTUSDT": {"assetClass": "Commodities", "historical": False},
    "XAGUSDT": {"assetClass": "Commodities", "historical": True},
    "PAXGUSDT": {"assetClass": "Commodities", "historical": True},
}

# Binance symbol -> the cTrader instrument it is compared against: (broker, account, symbol id, name).
PAIRS = {
    "BTCUSDT": ("icmarketssc", "48664595", "10026", "BTCUSD"),
    "XAUUSDT": ("icmarketssc", "48664595", "41", "XAUUSD"),
}


class BinanceError(RuntimeError):
    """Neither store could answer."""


class NotAvailable(RuntimeError):
    """The data does not exist for this instrument / range here: an n/a state, not an error."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class FabricUnavailable(RuntimeError):
    """No Fabric credentials / driver in this process."""


def is_binance(account):
    return account == ACCOUNT


def valid_symbol(symbol):
    return symbol in SYMBOLS


def pair_for_ctrader(account, symbol_id):
    """The Binance symbol paired with a cTrader (account, symbol id), or None."""
    for symbol, (_, acct, sid, _) in PAIRS.items():
        if acct == str(account) and sid == str(symbol_id):
            return symbol
    return None


# --- Time helpers ------------------------------------------------------------------------------

_utc = depth_source._utc
_micros = depth_source._micros


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat()


def _qt(moment):
    return depth_source._qdb_time(moment)


def _naive(moment):
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _floor_hour(moment):
    return moment.replace(minute=0, second=0, microsecond=0)


def _ceil_hour(moment):
    floor = _floor_hour(moment)
    return floor if floor == moment else floor + timedelta(hours=1)


def _from_epoch_s(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _num(value):
    """A float with QuestDB's summation noise (3.149999999999995) rounded to 12 significant digits."""
    if value is None:
        return None
    value = float(value)
    return float(f"{value:.12g}") if math.isfinite(value) else None


# --- Cache -------------------------------------------------------------------------------------

class Cache:
    """fn() memoised per key for `ttl` seconds. Per-key locks: callers of one key wait for its single query,
    other keys run in parallel. Errors are not cached. Bounded: the oldest quarter goes when full."""

    def __init__(self, clock=time.monotonic, max_entries=CACHE_MAX):
        self.clock = clock
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._locks = {}
        self._entries = {}

    def _fresh(self, key, ttl):
        hit = self._entries.get(key)
        return hit is not None and self.clock() - hit[0] < ttl, hit

    def get(self, key, ttl, fn):
        with self._lock:
            fresh, hit = self._fresh(key, ttl)
            if fresh:
                return hit[1]
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            with self._lock:
                fresh, hit = self._fresh(key, ttl)
                if fresh:
                    return hit[1]
            value = fn()
            with self._lock:
                self._entries[key] = (self.clock(), value)
                if len(self._entries) > self.max_entries:
                    oldest = sorted(self._entries, key=lambda k: self._entries[k][0])
                    for old in oldest[:len(oldest) // 4]:
                        self._entries.pop(old, None)
                        self._locks.pop(old, None)
            return value

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._locks.clear()


# --- Stores ------------------------------------------------------------------------------------

def call_with_timeout(fn, timeout):
    """fn() on a daemon thread; TimeoutError when it takes longer than `timeout`."""
    box = {}

    def target():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    worker = threading.Thread(target=target, daemon=True, name="binance-fabric")
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"no answer in {timeout:.0f} s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def fabric_query(sql, params=(), timeout=FABRIC_TIMEOUT_S):
    """Rows (tuples) of one read-only statement on Fabric SQL: one short-lived connection, time-bounded.

    Credentials as status.fabric_query: tools.fabric_sink.config reads the repo .env or - for the webapp's
    service user, which cannot read it - FABRIC_SERVER / FABRIC_DATABASE (axioma.service.d/fabric.conf) and the
    AZURE_* values systemd loads from .env into the process environment."""
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.append(root)
    try:
        from tools.fabric_sink import config as fabric_config
    except ImportError as exc:
        raise FabricUnavailable("Fabric client not installed") from exc
    try:
        conf = fabric_config.load_config()
    except Exception as exc:  # noqa: BLE001 - ConfigError / unreadable env: no credentials here
        raise FabricUnavailable("no Fabric credentials in this environment") from exc

    def go():
        try:
            import mssql_python  # noqa: F401  (ImportError here: no Fabric client in this environment)
        except ImportError as exc:
            raise FabricUnavailable("mssql-python not installed") from exc
        conn = fabric_config.connect(conf, autocommit=True)
        try:
            cur = conn.cursor()
            try:
                cur.execute(sql, params)
                return [tuple(r) for r in cur.fetchall()]
            finally:
                cur.close()
        finally:
            conn.close()

    return call_with_timeout(go, timeout)


def questdb_runner(url=None, timeout_s=QDB_TIMEOUT_S):
    return depth_source.QuestDepth(url, timeout_s=timeout_s).run


# --- The source --------------------------------------------------------------------------------

class BinanceData:
    """Every Binance read. `qdb(sql) -> [dict]`; `fabric(sql, params) -> [tuple]` (None = not configured)."""

    def __init__(self, qdb, fabric=None, now=None, cache=None):
        self.qdb = qdb
        self.fabric = fabric
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.cache = cache or Cache()
        self._trace = threading.local()

    # -- provenance: which stores the current request used, and why something is missing ------

    def begin(self):
        self._trace.used = []
        self._trace.notes = []

    def _used(self, name):
        used = getattr(self._trace, "used", None)
        if used is not None and name not in used:
            used.append(name)

    def _note(self, text):
        notes = getattr(self._trace, "notes", None)
        if notes is not None and text not in notes:
            notes.append(text)

    def provenance(self):
        used = getattr(self._trace, "used", None) or []
        notes = getattr(self._trace, "notes", None) or []
        return "+".join(used) or "cache", "; ".join(notes)

    def _na(self, what):
        _, notes = self.provenance()
        return NotAvailable(f"n/a for Binance: {what}" + (f" ({notes})" if notes else ""))

    # -- low level ----------------------------------------------------------------------------

    def _q(self, sql):
        try:
            rows = self.qdb(sql)
        except Exception as exc:  # noqa: BLE001 - DepthSourceError, URLError, ...
            raise BinanceError(f"QuestDB: {exc}") from None
        self._used("questdb")
        return rows

    def _f(self, sql, params=()):
        if self.fabric is None:
            raise FabricUnavailable("Fabric not configured")
        rows = self.fabric(sql, params)
        self._used("fabric")
        return rows

    @staticmethod
    def _sym(symbol):
        if symbol not in SYMBOLS:
            raise BinanceError(f"unknown Binance symbol {symbol!r}")
        return symbol

    def _cached(self, store, key, fn):
        return self.cache.get((store,) + key, LIVE_TTL_S if store == "questdb" else FABRIC_TTL_S, fn)

    # -- listing and anchors ------------------------------------------------------------------

    def last_seen(self):
        """{symbol: newest bn_book_ticker ts} from QuestDB (empty when QuestDB is down)."""
        def load():
            rows = self.qdb("SELECT symbol, ts FROM bn_book_ticker LATEST ON ts PARTITION BY symbol")
            return {r["symbol"]: _utc(r["ts"]) for r in rows if r.get("ts")}
        try:
            return self.cache.get(("last_seen",), LISTING_TTL_S, load)
        except Exception:  # noqa: BLE001
            log.warning("QuestDB unreachable; Binance instruments listed without last_seen", exc_info=True)
            return {}

    def instruments(self):
        """The `/api/symbols` rows of the Binance venue."""
        seen = self.last_seen()
        out = []
        for symbol, meta in SYMBOLS.items():
            pair = PAIRS.get(symbol)
            out.append({
                "symbolId": symbol,
                "broker": BROKER,
                "account": ACCOUNT,
                "name": symbol,
                "standardizedName": f"{symbol} (historical)" if meta["historical"] else symbol,
                "assetClass": meta["assetClass"],
                "lastSeen": _iso(seen[symbol]) if symbol in seen else None,
                "venue": BROKER,
                "venueLabel": VENUE_LABEL,
                "historical": meta["historical"],
                "pair": None if pair is None else {"broker": pair[0], "account": pair[1],
                                                    "symbolId": pair[2], "name": pair[3]},
            })
        return out

    def _qdb_first(self, table, symbol):
        """Oldest QuestDB row of the symbol in `table`. None: no row, or QuestDB down (read Fabric)."""
        def load():
            rows = self._q(f"SELECT ts FROM {table} WHERE symbol = '{symbol}' LIMIT 1")
            return _utc(rows[0]["ts"]) if rows and rows[0].get("ts") else None
        try:
            return self.cache.get(("first", table, symbol), FIRST_TTL_S, load)
        except BinanceError:
            log.warning("QuestDB unreachable; Binance %s %s read from Fabric", table, symbol, exc_info=True)
            self._note("QuestDB unreachable")
            return None

    def newest(self, symbol, table="bn_book_ticker"):
        """Newest exchange ts of the symbol: QuestDB, else Fabric (stopped symbols), else None."""
        symbol = self._sym(symbol)

        def from_qdb():
            rows = self._q(f"SELECT ts FROM {table} WHERE symbol = '{symbol}' LIMIT -1")
            return _utc(rows[0]["ts"]) if rows and rows[0].get("ts") else None
        try:
            found = self.cache.get(("newest", table, symbol), ANCHOR_TTL_S, from_qdb)
        except BinanceError:
            self._note("QuestDB unreachable")
            found = None
        if found is not None:
            return found

        since = self.now() - ANCHOR_LOOKBACK

        def from_fabric():
            rows = self._f(f"SELECT MAX(ts) FROM market.{table} WHERE symbol = ? AND ts >= ?",
                           (symbol, _naive(since)))
            return _utc(rows[0][0]) if rows and rows[0][0] is not None else None
        try:
            return self.cache.get(("newest-fabric", table, symbol), 60.0, from_fabric)
        except FabricUnavailable as exc:
            self._note(f"Fabric unavailable: {exc}")
        except Exception as exc:  # noqa: BLE001
            log.warning("Fabric newest-tick lookup failed", exc_info=True)
            self._note(f"Fabric failed: {type(exc).__name__}")
        return None

    def window(self, symbol, minutes):
        """(start, end) of the trailing `minutes` ending at the newest quote, half-open as queries._window."""
        newest = self.newest(symbol)
        if newest is None:
            raise self._na(f"no {symbol} data in the last {ANCHOR_LOOKBACK.days} days")
        one = timedelta(microseconds=1)
        return newest - timedelta(minutes=minutes) + one, newest + one

    # -- routing ------------------------------------------------------------------------------

    def segments(self, table, symbol, start, end):
        """[(store, start, end)] covering [start, end): Fabric before the QuestDB cutover, QuestDB after.

        The cutover is the symbol's oldest QuestDB row ceiled to the hour (the TTL drops whole hourly
        partitions, so from there on QuestDB is complete). A collection that began mid-hour inside the window
        is all in QuestDB, so such a window is not split for nothing."""
        first = self._qdb_first(table, symbol)
        if first is None:
            return [("fabric", start, end)]
        cutover = _ceil_hour(first)
        if start >= _floor_hour(first) and first > _floor_hour(first):
            cutover = min(cutover, start)
        if start >= cutover:
            return [("questdb", start, end)]
        if end <= cutover:
            return [("fabric", start, end)]
        return [("fabric", start, cutover), ("questdb", cutover, end)]

    def _gather(self, table, symbol, start, end, on_qdb, on_fabric):
        """Each segment on its store -> [(store, result)]. A failing QuestDB segment is retried on Fabric; a
        Fabric segment that cannot be read is skipped, with a note saying so."""
        out = []
        for store, s, e in self.segments(table, symbol, start, end):
            if store == "questdb":
                try:
                    out.append(("questdb", on_qdb(s, e)))
                    continue
                except BinanceError:
                    log.warning("QuestDB %s query failed; trying Fabric", table, exc_info=True)
                    self._note("QuestDB failed")
            try:
                out.append(("fabric", on_fabric(s, e)))
            except FabricUnavailable as exc:
                self._note(f"history before {_iso(e)[:16]}Z needs Fabric, unavailable here ({exc})")
            except Exception as exc:  # noqa: BLE001 - Fabric error / timeout: degrade, never 500
                log.warning("Fabric %s query failed", table, exc_info=True)
                self._note(f"Fabric query failed: {type(exc).__name__}")
        return out

    # -- bucketed top of book -----------------------------------------------------------------

    def series_range(self, symbol, start, end, bin_seconds):
        """Rows shaped like queries.series_range: bucket, timestamp, best_bid, best_ask, rel_spread,
        rel_vwap_spread (None: Binance has no VWAP), imbalance_ratio (mean top-of-book quantity imbalance),
        events (book-ticker updates)."""
        symbol = self._sym(symbol)
        width = int(bin_seconds)

        def qdb(s, e):
            return self._cached("questdb", ("series", symbol, s, e, width), lambda: [
                series_row(_utc(r["ts"]), _utc(r["last_ts"]), r["bid"], r["ask"], r["imb"], r["events"])
                for r in self._q(
                    "SELECT ts, max(ts) last_ts, last(bid_px) bid, last(ask_px) ask, "
                    "avg((bid_qty - ask_qty) / (bid_qty + ask_qty)) imb, count() events FROM bn_book_ticker "
                    f"WHERE symbol = '{symbol}' AND ts >= '{_qt(s)}' AND ts < '{_qt(e)}' "
                    f"SAMPLE BY {width}s ALIGN TO CALENDAR")])

        def fabric(s, e):
            # Hour-aligned so the piece is reused across polls; trimmed to the window below.
            fs, fe = _floor_hour(s), _ceil_hour(e)
            rows = self._cached("fabric", ("series", symbol, fs, fe, width), lambda: [
                series_row(_from_epoch_s(k * width), _utc(ts), bid, ask, imb, n)
                for k, ts, bid, ask, n, imb in self._f(
                    # Per bucket: count, mean imbalance and the newest ts; then the book at that ts (highest
                    # update_id on a tie). Twice as fast on Fabric as one ROW_NUMBER pass over the raw rows.
                    f"SELECT g.k, g.lt, t.bid_px, t.ask_px, g.events, g.imb FROM (SELECT DATEDIFF_BIG(second, "
                    f"'1970-01-01', ts) / {width} AS k, MAX(ts) AS lt, COUNT_BIG(*) AS events, "
                    "AVG((bid_qty - ask_qty) / NULLIF(bid_qty + ask_qty, 0)) AS imb FROM market.bn_book_ticker "
                    f"WHERE symbol = ? AND ts >= ? AND ts < ? GROUP BY DATEDIFF_BIG(second, '1970-01-01', ts) / {width}"
                    ") g CROSS APPLY (SELECT TOP 1 bid_px, ask_px FROM market.bn_book_ticker x WHERE x.symbol = ? "
                    "AND x.ts = g.lt AND x.ts >= ? AND x.ts < ? ORDER BY x.update_id DESC) t ORDER BY g.k",
                    (symbol, _naive(fs), _naive(fe), symbol, _naive(fs), _naive(fe)))])
            return trim_buckets(rows, s, e, width)

        parts = self._gather("bn_book_ticker", symbol, start, end, qdb, fabric)
        return merge_series([rows for _, rows in parts])

    def series(self, symbol, minutes, bin_seconds):
        start, end = self.window(symbol, minutes)
        rows = self.series_range(symbol, start, end, bin_seconds)
        if not rows:
            raise self._na(f"no {symbol} quotes in this window")
        return rows

    def tick_gaps(self, symbol, minutes):
        """analytics.tick_gaps' payload from a server-side gap histogram (the ticks never leave the store)."""
        symbol = self._sym(symbol)
        start, end = self.window(symbol, minutes)

        def qdb(s, e):
            return self._cached("questdb", ("gaps", symbol, s, e), lambda: [
                (r["g"], r["n"], r["ev"]) for r in self._q(
                    "SELECT g, count() n, sum(c) ev FROM (SELECT ts, c, datediff('T', ts, lag(ts) OVER "
                    "(ORDER BY ts)) g FROM (SELECT ts, count() c FROM bn_book_ticker "
                    f"WHERE symbol = '{symbol}' AND ts >= '{_qt(s)}' AND ts < '{_qt(e)}' SAMPLE BY 1T)) "
                    "GROUP BY g")])

        def fabric(s, e):
            return self._cached("fabric", ("gaps", symbol, s, e), lambda: [tuple(r) for r in self._f(
                "WITH m AS (SELECT DATEDIFF_BIG(millisecond, '1970-01-01', ts) AS ms, COUNT_BIG(*) AS c "
                "FROM market.bn_book_ticker WHERE symbol = ? AND ts >= ? AND ts < ? "
                "GROUP BY DATEDIFF_BIG(millisecond, '1970-01-01', ts)), "
                "d AS (SELECT ms - LAG(ms) OVER (ORDER BY ms) AS g, c FROM m) "
                "SELECT g, COUNT_BIG(*) AS n, SUM(c) AS ev FROM d GROUP BY g",
                (symbol, _naive(s), _naive(e)))])

        parts = self._gather("bn_book_ticker", symbol, start, end, qdb, fabric)
        hist = [row for _, rows in parts for row in rows]
        if not hist:
            raise self._na(f"no {symbol} quotes in this window")
        return gaps_from_histogram(hist)

    def hourly_counts(self, symbol, start, end):
        """{hour start: book-ticker updates} over [start, end) (hour granularity)."""
        symbol = self._sym(symbol)

        def qdb(s, e):
            return self._cached("questdb", ("hours", symbol, s, e), lambda: [
                (_utc(r["ts"]), r["n"]) for r in self._q(
                    f"SELECT ts, count() n FROM bn_book_ticker WHERE symbol = '{symbol}' "
                    f"AND ts >= '{_qt(s)}' AND ts < '{_qt(e)}' SAMPLE BY 1h ALIGN TO CALENDAR")])

        def fabric(s, e):
            fs, fe = _floor_hour(s), _ceil_hour(e)
            rows = self._cached("fabric", ("hours", symbol, fs, fe), lambda: [
                (_from_epoch_s(h * 3600), n) for h, n in self._f(
                    "SELECT DATEDIFF_BIG(hour, '1970-01-01', ts) AS h, COUNT_BIG(*) FROM market.bn_book_ticker "
                    "WHERE symbol = ? AND ts >= ? AND ts < ? GROUP BY DATEDIFF_BIG(hour, '1970-01-01', ts)",
                    (symbol, _naive(fs), _naive(fe)))])
            return [(h, n) for h, n in rows if _floor_hour(s) <= h < e]

        counts = {}
        for _, rows in self._gather("bn_book_ticker", symbol, start, end, qdb, fabric):
            for hour, n in rows:
                counts[hour] = counts.get(hour, 0) + int(n or 0)
        return counts

    def activity(self, symbol, days):
        """/api/activity: updates per UTC hour of day over the trailing `days` (anchored on the newest quote)."""
        start, end = self.window(symbol, days * 1440)
        counts = self.hourly_counts(symbol, start, end)
        if not counts:
            raise self._na(f"no {symbol} quotes in this window")
        by_hour = {}
        for hour, n in counts.items():
            by_hour[hour.hour] = by_hour.get(hour.hour, 0) + n
        return [{"hour": h, "events": by_hour[h]} for h in sorted(by_hour)]

    def activity_days(self, symbol, days):
        """/api/activity-days: updates per UTC day over the last `days` (not anchored, as queries.activity_days)."""
        end = self.now() + timedelta(microseconds=1)
        start = _floor_hour(end - timedelta(days=days))
        by_day = {}
        for hour, n in self.hourly_counts(symbol, start, end).items():
            day = hour.date().isoformat()
            by_day[day] = by_day.get(day, 0) + n
        return [{"day": d, "events": by_day[d]} for d in sorted(by_day)]

    # -- book ----------------------------------------------------------------------------------

    def book(self, symbol):
        """The newest 5-level snapshot in /api/book's shape (None when none is on record)."""
        symbol = self._sym(symbol)
        cols = ["ts"] + [f"{side}_{kind}_{i}" for side in ("bid", "ask") for kind in ("px", "qty")
                         for i in range(1, BOOK_LEVELS + 1)] + ["bid_qty_sum_5", "ask_qty_sum_5"]
        row = None
        try:
            rows = self._cached("questdb", ("book", symbol), lambda: self._q(
                f"SELECT {', '.join(cols)} FROM bn_book_l5 WHERE symbol = '{symbol}' LIMIT -1"))
            row = rows[0] if rows else None
        except BinanceError:
            self._note("QuestDB unreachable")
        if row is None:
            since = self.now() - ANCHOR_LOOKBACK
            try:
                found = self.cache.get(("fabric", "book", symbol), 60.0, lambda: self._f(
                    f"SELECT TOP 1 {', '.join(cols)} FROM market.bn_book_l5 WHERE symbol = ? AND ts >= ? "
                    "ORDER BY ts DESC", (symbol, _naive(since))))
            except FabricUnavailable as exc:
                self._note(f"Fabric unavailable: {exc}")
                raise self._na(f"no recent {symbol} book in QuestDB") from None
            if not found:
                return None
            row = dict(zip(cols, found[0]))
        return book_payload(row)

    # -- trades: ticks, order flow, volume at price -------------------------------------------

    def trades(self, symbol, limit):
        """The newest trades, newest first, each with the prevailing top of book: /api/ticks rows plus
        kind / price / qty. The side is the aggressor's (is_buyer_maker: the seller hit the bid)."""
        symbol = self._sym(symbol)
        limit = int(limit)
        newest = self.newest(symbol, "bn_agg_trade")
        if newest is None:
            raise self._na(f"no {symbol} trades in the last {ANCHOR_LOOKBACK.days} days")
        since = newest - timedelta(hours=1)
        first = self._qdb_first("bn_agg_trade", symbol)
        rows = None
        if first is not None and first <= newest:
            try:
                rows = self._cached("questdb", ("trades", symbol, limit), lambda: [
                    (_utc(r["ts"]), r["agg_id"], r["price"], r["qty"], r["is_buyer_maker"], r["bid_px"],
                     r["ask_px"], r["bid_qty"], r["ask_qty"]) for r in self._q(
                        "SELECT t.ts, t.agg_id, t.price, t.qty, t.is_buyer_maker, q.bid_px, q.ask_px, q.bid_qty, "
                        "q.ask_qty FROM (SELECT ts, symbol, agg_id, price, qty, is_buyer_maker FROM bn_agg_trade "
                        f"WHERE symbol = '{symbol}' AND ts >= '{_qt(since)}' LIMIT -{limit}) t ASOF JOIN "
                        "(SELECT ts, symbol, bid_px, ask_px, bid_qty, ask_qty FROM bn_book_ticker "
                        f"WHERE symbol = '{symbol}' AND ts >= '{_qt(since - timedelta(minutes=5))}') q "
                        "ON (symbol)")])
            except BinanceError:
                self._note("QuestDB failed")
        if rows is None:
            try:
                rows = self.cache.get(("fabric", "trades", symbol, limit, newest), 60.0, lambda: [
                    (_utc(r[0]),) + tuple(r[1:]) for r in self._f(
                        f"SELECT TOP {limit} t.ts, t.agg_id, t.price, t.qty, t.is_buyer_maker, q.bid_px, "
                        "q.ask_px, q.bid_qty, q.ask_qty FROM market.bn_agg_trade t OUTER APPLY (SELECT TOP 1 "
                        "bid_px, ask_px, bid_qty, ask_qty FROM market.bn_book_ticker b WHERE b.symbol = t.symbol "
                        "AND b.ts <= t.ts AND b.ts >= DATEADD(minute, -5, t.ts) ORDER BY b.ts DESC) q "
                        "WHERE t.symbol = ? AND t.ts >= ? ORDER BY t.ts DESC",
                        (symbol, _naive(since)))][::-1])
            except FabricUnavailable as exc:
                self._note(f"Fabric unavailable: {exc}")
                raise self._na(f"{symbol} trades are older than QuestDB's horizon") from None
        return [trade_tick(*r) for r in reversed(rows)]

    def flow_range(self, symbol, start, end, bin_seconds):
        """[(bucket, buy_qty, sell_qty, buy_trades, trades)] from bn_agg_trade, signed by the aggressor."""
        symbol = self._sym(symbol)
        width = int(bin_seconds)

        def qdb(s, e):
            return self._cached("questdb", ("flow", symbol, s, e, width), lambda: [
                (_utc(r["ts"]), r["buy_qty"], r["sell_qty"], r["buy_n"], r["n"]) for r in self._q(
                    "SELECT ts, sum(CASE WHEN is_buyer_maker THEN 0.0 ELSE qty END) buy_qty, "
                    "sum(CASE WHEN is_buyer_maker THEN qty ELSE 0.0 END) sell_qty, "
                    "sum(CASE WHEN is_buyer_maker THEN 0 ELSE 1 END) buy_n, count() n FROM bn_agg_trade "
                    f"WHERE symbol = '{symbol}' AND ts >= '{_qt(s)}' AND ts < '{_qt(e)}' "
                    f"SAMPLE BY {width}s ALIGN TO CALENDAR")])

        def fabric(s, e):
            fs, fe = _floor_hour(s), _ceil_hour(e)
            rows = self._cached("fabric", ("flow", symbol, fs, fe, width), lambda: [
                (_from_epoch_s(k * width), b, sq, bn, n) for k, b, sq, bn, n in self._f(
                    f"SELECT DATEDIFF_BIG(second, '1970-01-01', ts) / {width} AS k, "
                    "SUM(CASE WHEN is_buyer_maker = 1 THEN 0.0 ELSE qty END), "
                    "SUM(CASE WHEN is_buyer_maker = 1 THEN qty ELSE 0.0 END), "
                    "SUM(CASE WHEN is_buyer_maker = 1 THEN 0 ELSE 1 END), COUNT_BIG(*) "
                    "FROM market.bn_agg_trade WHERE symbol = ? AND ts >= ? AND ts < ? "
                    f"GROUP BY DATEDIFF_BIG(second, '1970-01-01', ts) / {width} ORDER BY k",
                    (symbol, _naive(fs), _naive(fe)))])
            low = _from_epoch_s((_micros(s) // 1_000_000 // width) * width)
            return [r for r in rows if low <= r[0] < e]

        merged = {}
        for _, rows in self._gather("bn_agg_trade", symbol, start, end, qdb, fabric):
            for bucket, buy, sell, buy_n, n in rows:
                acc = merged.setdefault(bucket, [0.0, 0.0, 0, 0])
                acc[0] += float(buy or 0)
                acc[1] += float(sell or 0)
                acc[2] += int(buy_n or 0)
                acc[3] += int(n or 0)
        return [(b,) + tuple(merged[b]) for b in sorted(merged)]

    def order_flow(self, symbol, minutes, bin_seconds):
        """/api/order-flow from real trades (no proxy): see flow_payload."""
        start, end = self.window(symbol, minutes)
        rows = self.flow_range(symbol, start, end, bin_seconds)
        if not rows:
            raise self._na(f"no {symbol} trades in this window")
        book, levels = self.book_imbalance(symbol, start, end)
        return flow_payload(rows, book, levels)

    def trade_impact(self, symbol, minutes, bin_seconds):
        """/api/impact from real trades: analytics.trade_burst_impact over the window's quote buckets and flow."""
        start, end = self.window(symbol, minutes)
        flow = self.flow_range(symbol, start, end, bin_seconds)
        if not flow:
            raise self._na(f"no {symbol} trades in this window")
        quotes = self.series_range(symbol, start, end, bin_seconds)
        return analytics.trade_burst_impact(quotes, flow, bin_seconds=bin_seconds)

    def book_imbalance(self, symbol, start, end):
        """(imbalance, levels): the 5-level depth imbalance (sum bid qty - sum ask qty) / (sum both), averaged
        over at most BOOK_SAMPLES snapshot buckets of [start, end), from one bounded QuestDB query on
        bn_book_l5 (the window beyond QuestDB's horizon has no L5 rows there and is simply absent). Falls back
        to the mean top-of-book quantity ratio, levels 1, when L5 has no rows or QuestDB fails."""
        step = max(1, -(-int((end - start).total_seconds()) // BOOK_SAMPLES))
        try:
            rows = self._cached("questdb", ("book5", symbol, start, end), lambda: [
                (r["bid"], r["ask"]) for r in self._q(
                    "SELECT ts, avg(bid_qty_sum_5) bid, avg(ask_qty_sum_5) ask FROM bn_book_l5 "
                    f"WHERE symbol = '{symbol}' AND ts >= '{_qt(start)}' AND ts < '{_qt(end)}' "
                    f"SAMPLE BY {step}s ALIGN TO CALENDAR")])
            ratios = [(b - a) / (b + a) for b, a in rows if b is not None and a is not None and b + a > 0]
            if ratios:
                return sum(ratios) / len(ratios), BOOK_LEVELS
        except BinanceError:
            self._note("QuestDB failed")
        try:
            quotes = self.series_range(symbol, start, end, 60)
            ratios = [r["imbalance_ratio"] for r in quotes if r.get("imbalance_ratio") is not None]
            return (sum(ratios) / len(ratios) if ratios else None), 1
        except BinanceError:
            return None, 1

    def volume_at_price(self, symbol, window_minutes, fresh=False):
        """A VolumeAtPriceProfile of real traded quantity per trade price over the trailing `window_minutes`,
        ending at the newest trade. Computed on request (cached), never written to the record store: `vap_run`
        stays the cTrader record."""
        symbol = self._sym(symbol)
        newest = self.newest(symbol, "bn_agg_trade")
        if newest is None:
            raise self._na(f"no {symbol} trades in the last {ANCHOR_LOOKBACK.days} days")
        end = newest + timedelta(microseconds=1)
        start = end - timedelta(minutes=window_minutes)

        def qdb(s, e):
            def load():
                return [(r["price"], r["vol"], r["n"]) for r in self._q(
                    "SELECT price, sum(qty) vol, count() n FROM bn_agg_trade "
                    f"WHERE symbol = '{symbol}' AND ts >= '{_qt(s)}' AND ts < '{_qt(e)}' GROUP BY price")]
            return load() if fresh else self._cached("questdb", ("vap", symbol, s, e), load)

        def fabric(s, e):
            return self._cached("fabric", ("vap", symbol, s, e), lambda: [tuple(r) for r in self._f(
                "SELECT price, SUM(qty), COUNT_BIG(*) FROM market.bn_agg_trade "
                "WHERE symbol = ? AND ts >= ? AND ts < ? GROUP BY price", (symbol, _naive(s), _naive(e)))])

        parts = self._gather("bn_agg_trade", symbol, start, end, qdb, fabric)
        levels = {}
        for _, rows in parts:
            for price, vol, n in rows:
                acc = levels.setdefault(float(price), [0.0, 0])
                acc[0] += float(vol or 0)
                acc[1] += int(n or 0)
        if not levels:
            raise self._na(f"no {symbol} trades in this window")
        return {
            "symbol_id": symbol,
            "window_minutes": window_minutes,
            "as_of": _iso(newest),
            "computed_at": _iso(self.now()),
            **vap_from_levels(levels),
            "source": "+".join(sorted({store for store, _ in parts})),
            "volume_unit": "traded quantity",
        }

    # -- comparison ---------------------------------------------------------------------------

    def mark(self, symbol, at):
        """Mark / index / funding at or before `at` (None when not on record within the hour before)."""
        symbol = self._sym(symbol)
        cols = ("ts", "mark_px", "index_px", "funding_rate", "next_funding_ts")
        row = None
        first = self._qdb_first("bn_mark_price", symbol)
        if first is not None and first <= at:
            try:
                rows = self._cached("questdb", ("mark", symbol, at), lambda: self._q(
                    f"SELECT {', '.join(cols)} FROM bn_mark_price WHERE symbol = '{symbol}' "
                    f"AND ts >= '{_qt(at - timedelta(hours=1))}' AND ts <= '{_qt(at)}' LIMIT -1"))
                row = rows[0] if rows else None
            except BinanceError:
                row = None
        if row is None:
            try:
                found = self._cached("fabric", ("mark", symbol, at), lambda: self._f(
                    f"SELECT TOP 1 {', '.join(cols)} FROM market.bn_mark_price WHERE symbol = ? AND ts <= ? "
                    "AND ts >= ? ORDER BY ts DESC", (symbol, _naive(at), _naive(at - timedelta(hours=1)))))
            except Exception:  # noqa: BLE001 - funding is a read-out on the comparison panel, not essential
                found = None
            if not found:
                return None
            row = dict(zip(cols, found[0]))
        return mark_payload(row)


# --- Pure helpers (tested directly) ----------------------------------------------------------------

def series_row(bucket, last_ts, bid, ask, imb, events):
    bid, ask = _num(bid), _num(ask)
    mid = (bid + ask) / 2 if bid is not None and ask is not None else None
    return {
        "bucket": _iso(bucket),
        "timestamp": _iso(last_ts) if last_ts is not None else None,
        "best_bid": bid,
        "best_ask": ask,
        "rel_spread": (ask - bid) / mid if mid else None,
        "rel_vwap_spread": None,
        "imbalance_ratio": _num(imb),
        "events": int(events or 0),
    }


def _bucket_micros(row):
    return _micros(_utc(row["bucket"]))


def trim_buckets(rows, start, end, bin_seconds):
    """Bucketed rows of an hour-aligned fetch, cut to the buckets that overlap [start, end)."""
    width = bin_seconds * 1_000_000
    low = (_micros(start) // width) * width
    high = _micros(end)
    return [r for r in rows if low <= _bucket_micros(r) < high]


def merge_series(parts):
    """Concatenate per-store series. A bucket present in two stores (a straddled cutover) keeps the later
    store's book and the summed event count."""
    by_bucket = {}
    for rows in parts:
        for r in rows:
            key = _bucket_micros(r)
            prev = by_bucket.get(key)
            merged = dict(r)
            if prev is not None:
                merged["events"] = prev["events"] + r["events"]
            by_bucket[key] = merged
    return [by_bucket[k] for k in sorted(by_bucket)]


def gaps_from_histogram(hist):
    """analytics.tick_gaps' payload from [(gap_ms or None, distinct milliseconds, events)].

    A None gap is a segment's first millisecond (no predecessor). Equal to analytics.tick_gaps over the
    per-millisecond rows, without shipping them."""
    events = sum(int(ev or 0) for _, _, ev in hist)
    distinct = sum(int(n or 0) for _, n, _ in hist)
    gaps = {}
    for gap, n, _ in hist:
        if gap is not None:
            gaps[int(gap)] = gaps.get(int(gap), 0) + int(n or 0)
    edges = analytics.GAP_EDGES_MS
    bins = [{"from_ms": lo, "to_ms": hi,
             "count": sum(c for g, c in gaps.items() if g >= lo and (hi is None or g < hi))}
            for lo, hi in zip(edges, edges[1:] + [None])]
    return {
        "events": events,
        "distinct_timestamps": distinct,
        "shared_timestamp_share": (events - distinct) / events if events else None,
        "median_gap_ms": weighted_median(gaps),
        "bins": bins,
    }


def weighted_median(counts):
    """statistics.median of the multiset {value: count} (None when empty)."""
    total = sum(counts.values())
    if total == 0:
        return None
    ordered = sorted(counts.items())

    def nth(k):
        seen = 0
        for value, c in ordered:
            seen += c
            if k < seen:
                return value
        return ordered[-1][0]

    if total % 2:
        return nth(total // 2)
    return (nth(total // 2 - 1) + nth(total // 2)) / 2


def book_payload(row):
    """A bn_book_l5 row -> /api/book's shape ([price, quantity] levels, touch first)."""
    def side(name):
        return [[_num(row[f"{name}_px_{i}"]), _num(row.get(f"{name}_qty_{i}"))]
                for i in range(1, BOOK_LEVELS + 1) if row.get(f"{name}_px_{i}") is not None]
    bids, asks = side("bid"), side("ask")
    return {
        "timestamp": _iso(_utc(row["ts"])),
        "best_bid": bids[0][0] if bids else None,
        "best_ask": asks[0][0] if asks else None,
        "total_bid": _num(row.get("bid_qty_sum_5")),
        "total_ask": _num(row.get("ask_qty_sum_5")),
        "bids": bids,
        "asks": asks,
    }


def trade_tick(ts, agg_id, price, qty, buyer_maker, bid, ask, bid_qty, ask_qty):
    bid, ask = _num(bid), _num(ask)
    return {
        "timestamp": _iso(ts),
        "seq": agg_id,
        "bid": bid,
        "ask": ask,
        "spread": None if bid is None or ask is None else round(ask - bid, 10),
        "bid_size": _num(bid_qty),
        "ask_size": _num(ask_qty),
        "side": "sell" if buyer_maker else "buy",
        "kind": "trade",
        "price": _num(price),
        "qty": _num(qty),
    }


def flow_payload(rows, book_imbalance=None, book_levels=1):
    """/api/order-flow's shape from [(bucket, buy_qty, sell_qty, buy_trades, trades)].

    signed = buy quantity - sell quantity per bucket (aggressor side); buy/sell_events are trade counts and
    buy/sell_volume quantities; imbalance is on quantity; book_imbalance is over `book_levels` book levels. `basis: "trades"` tells the UI this is not a proxy."""
    series, cumulative = [], 0.0
    buy_qty = sell_qty = 0.0
    buy_n = sell_n = 0
    for bucket, buy, sell, b_n, n in rows:
        signed = buy - sell
        cumulative += signed
        buy_qty += buy
        sell_qty += sell
        buy_n += b_n
        sell_n += n - b_n
        series.append({"bucket": _iso(bucket), "signed": _num(signed), "cumulative": _num(cumulative)})
    total = buy_qty + sell_qty
    return {
        "proxy": "aggressor-signed traded quantity (Binance aggTrade)",
        "basis": "trades",
        "series": series,
        "buy_events": buy_n,
        "sell_events": sell_n,
        "buy_volume": _num(buy_qty),
        "sell_volume": _num(sell_qty),
        "imbalance": _num((buy_qty - sell_qty) / total) if total else None,
        "book_imbalance": _num(book_imbalance),
        "book_levels": book_levels,
    }


def vap_from_levels(levels):
    """analytics.volume_at_price over {trade price: [quantity, trades]}; a bin's `ticks` counts trades."""
    profile = analytics.volume_at_price(
        [{"best_bid": p, "best_ask": p, "volume": v} for p, (v, _) in levels.items()], 1.0)
    bins = profile["bins"]
    if len(bins) > 1:
        step = bins[1]["price"] - bins[0]["price"]
        lo = bins[0]["price"] - step / 2
        trades = [0] * len(bins)
        for price, (_, n) in levels.items():
            trades[min(len(bins) - 1, max(0, int((price - lo) / step)))] += n
        for b, n in zip(bins, trades):
            b["ticks"] = n
    elif bins:
        bins[0]["ticks"] = sum(n for _, n in levels.values())
    return profile


def mark_payload(row):
    mark_px, index_px = _num(row.get("mark_px")), _num(row.get("index_px"))
    nxt = row.get("next_funding_ts")
    return {
        "timestamp": _iso(_utc(row["ts"])),
        "mark_price": mark_px,
        "index_price": index_px,
        "funding_rate": _num(row.get("funding_rate")),
        "next_funding": _iso(_utc(nxt)) if nxt else None,
        "premium_bp": _num((mark_px / index_px - 1) * 10_000) if mark_px and index_px else None,
    }


def basis(binance_rows, ctrader_rows):
    """Join two bucketed series on the bucket and derive the basis, Binance mid / cTrader mid - 1, in bp.

    Buckets are matched on epoch time (the stores format ISO stamps differently). Returns (points, summary):
    every bucket either side has, null where a side has no two-sided book; the summary is over the buckets
    where both sides have a mid."""
    def mids(rows):
        out = {}
        for r in rows:
            bid, ask = r.get("best_bid"), r.get("best_ask")
            out[_bucket_micros(r)] = (bid + ask) / 2 if bid is not None and ask is not None else None
        return out

    bn, ct = mids(binance_rows), mids(ctrader_rows)
    points, values = [], []
    for key in sorted(set(bn) | set(ct)):
        b, c = bn.get(key), ct.get(key)
        bp = (b / c - 1) * 10_000 if b is not None and c else None
        if bp is not None:
            values.append(bp)
        points.append({"bucket": _iso(depth_source.EPOCH + timedelta(microseconds=key)),
                       "binance_mid": b, "ctrader_mid": c, "basis_bp": bp})
    if not values:
        return points, {"n": 0, "last": None, "mean": None, "median": None, "min": None, "max": None,
                        "std": None}
    mean = sum(values) / len(values)
    std = math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1)) if len(values) > 1 else None
    return points, {"n": len(values), "last": values[-1], "mean": mean, "median": median(values),
                    "min": min(values), "max": max(values), "std": std}


def _off(name):
    return os.environ.get(name, "1").strip().lower() in ("0", "false", "no", "off")


def make_source(url=None):
    """The production source: QuestDB over HTTP (QUESTDB_URL or the local default) plus Fabric SQL.
    WEBAPP_BINANCE=0 turns the venue off (None); WEBAPP_BINANCE_FABRIC=0 keeps it to QuestDB."""
    if _off("WEBAPP_BINANCE"):
        return None
    return BinanceData(questdb_runner(url), None if _off("WEBAPP_BINANCE_FABRIC") else fabric_query)
