"""Raw cTrader depth rows from QuestDB `ct_depth` (live, <= 47 h) or Fabric `market.ct_depth` (history).

DATA_PLATFORM.md sections 3.4 / 4 / 10 (P7d). `export_flat.py` and the webapp read 10-second buckets and
per-millisecond counts from Kusto `agg_dom`; these sources return the *same row shapes* from the raw rows, so the
analytics code downstream does not change. Selection is by env (`EXPORT_FLAT_SOURCE`, `WEBAPP_RAW_SOURCE`), and the
default stays Kusto. `PlatformDepth` (WEBAPP_RAW_SOURCE=platform, production since 2026-11-23) serves every cTrader
read of the webapp without Kusto: QuestDB inside its horizon, Fabric for older windows or streams QuestDB lost.

Semantics copied from the KQL queries (queries.series_range / tick_times_range):
  * bucket   = floor(ts, bin_seconds), reported as an ISO string with an explicit +00:00 offset;
  * book     = the row with the greatest (ts, event_seq) in the bucket (KQL arg_max(timestamp) has no tie rule);
  * imbalance_ratio = mean over non-null values; events = row count;
  * ticks    = row count per epoch millisecond.
Prices are the raw (x PRICE_SCALE) values the collector sends, like `agg_dom`; callers divide as they do today.
No credentials are read here beyond what `tools.fabric_sink.config` already parses from the repo .env.
"""
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_QUESTDB_URL = "http://127.0.0.1:9000"
# QuestDB keeps ct_depth for 47 h (TTL 47 HOURS; the hot store holds < 48 h): a window reaching further back is
# incomplete. A copy of dataplane.p9.KEEP_H (the webapp does not import dataplane); check_p9 (readers) fails if it
# exceeds it.
QUESTDB_HORIZON_HOURS = 47
SOURCES = ("kusto", "questdb", "fabric")
_DIGITS = re.compile(r"^[0-9]+$")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FIELDS = ("ts", "event_seq", "best_bid", "best_ask", "imbalance_ratio", "rel_spread", "rel_vwap_spread")


class DepthSourceError(RuntimeError):
    pass


def _digits(value, what):
    """Instrument ids are interpolated into SQL text for QuestDB, so they must be plain digits."""
    text = str(value)
    if not _DIGITS.match(text):
        raise DepthSourceError(f"{what} must be numeric, got {text!r}")
    return text


def _utc(value):
    """QuestDB ISO text / datetime (naive = UTC) -> aware UTC datetime."""
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _iso_or_none(value):
    return _utc(value).isoformat() if value not in (None, "") else None


def _book_row(r):
    """A latest-book row (ts, best_bid, best_ask, total_bid, total_ask, bids, asks) in Kusto's shape: `timestamp`
    ISO text, the level arrays as JSON text."""
    def text(v):
        return v if v is None or isinstance(v, str) else json.dumps(v)
    return {"timestamp": _iso_or_none(r["ts"]), "best_bid": r.get("best_bid"), "best_ask": r.get("best_ask"),
            "total_bid": r.get("total_bid"), "total_ask": r.get("total_ask"),
            "bids": text(r.get("bids")), "asks": text(r.get("asks"))}


def _tick_row(r):
    return {"timestamp": _iso_or_none(r["ts"]), "eventSeq": r.get("event_seq"), "best_bid": r.get("best_bid"),
            "best_ask": r.get("best_ask"), "total_bid": r.get("total_bid"), "total_ask": r.get("total_ask")}


def _micros(moment):
    delta = moment - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


# --- Shared bucketing (pure) ---------------------------------------------------

def bucket_series(rows, bin_seconds):
    """Raw rows (FIELDS, `ts` an aware datetime) -> the rows `queries.series_range` returns."""
    width = bin_seconds * 1_000_000
    groups = {}
    for r in rows:
        if r.get("ts") is None:
            continue
        groups.setdefault(_micros(r["ts"]) // width, []).append(r)
    out = []
    for key in sorted(groups):
        group = groups[key]
        last = max(group, key=lambda r: (_micros(r["ts"]), r.get("event_seq") or 0))
        ratios = [r["imbalance_ratio"] for r in group if r.get("imbalance_ratio") is not None]
        out.append({
            "bucket": datetime.fromtimestamp(key * bin_seconds, tz=timezone.utc).isoformat(),
            "timestamp": last["ts"].isoformat(),
            "best_bid": last.get("best_bid"),
            "best_ask": last.get("best_ask"),
            "rel_spread": last.get("rel_spread"),
            "rel_vwap_spread": last.get("rel_vwap_spread"),
            "imbalance_ratio": sum(ratios) / len(ratios) if ratios else None,
            "events": len(group),
        })
    return out


def tick_counts(rows):
    """Raw rows -> `[{epoch_ms, events}]` ascending, as `queries.tick_times_range` returns."""
    counts = {}
    for r in rows:
        if r.get("ts") is not None:
            ms = _micros(r["ts"]) // 1000
            counts[ms] = counts.get(ms, 0) + 1
    return [{"epoch_ms": ms, "events": counts[ms]} for ms in sorted(counts)]


class DepthSource:
    """Subclasses supply `raw_rows`, `symbols` and `first_tick`; the shapes below are shared."""
    name = "depth"
    is_depth_source = True

    def raw_rows(self, account, symbol_id, start, end):
        raise NotImplementedError

    def symbols(self, start, end):
        raise NotImplementedError

    def first_tick(self):
        raise NotImplementedError

    def series(self, account, symbol_id, start, end, bin_seconds):
        return bucket_series(self.raw_rows(account, symbol_id, start, end), bin_seconds)

    def ticks(self, account, symbol_id, start, end):
        return tick_counts(self.raw_rows(account, symbol_id, start, end))

    def check_range(self, start, end, now=None):
        """Raise when the window cannot be served completely by this store."""


# --- QuestDB (live) ----------------------------------------------------------------

def _qdb_time(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class QuestDepth(DepthSource):
    """HTTP /exec reader, read-only SELECTs (same transport as ctrader_autotrade's qdb_binance_source)."""
    name = "questdb"

    def __init__(self, url=None, timeout_s=30.0):
        self.url = (url or DEFAULT_QUESTDB_URL).rstrip("/")
        self.timeout_s = timeout_s

    def run(self, query):
        target = f"{self.url}/exec?" + urllib.parse.urlencode({"query": query})
        try:
            with urllib.request.urlopen(target, timeout=self.timeout_s) as fh:
                data = json.load(fh)
        except Exception as exc:
            raise DepthSourceError(f"QuestDB {type(exc).__name__}: {str(exc)[:200]}") from None
        if "error" in data:
            raise DepthSourceError(f"QuestDB: {str(data['error'])[:300]}")
        cols = [c["name"] for c in data.get("columns", [])]
        return [dict(zip(cols, row)) for row in data.get("dataset", [])]

    def check_range(self, start, end, now=None):
        now = now or datetime.now(timezone.utc)
        horizon = now.timestamp() - QUESTDB_HORIZON_HOURS * 3600
        if start.timestamp() < horizon:
            raise DepthSourceError(
                f"QuestDB ct_depth holds {QUESTDB_HORIZON_HOURS} h; {start:%Y-%m-%dT%H:%M}Z is older. "
                "Use EXPORT_FLAT_SOURCE=fabric for a backfill.")

    def raw_rows(self, account, symbol_id, start, end):
        rows = self.run(
            f"SELECT {', '.join(FIELDS)} FROM ct_depth "
            f"WHERE account = '{_digits(account, 'account')}' AND symbol_id = '{_digits(symbol_id, 'symbol_id')}' "
            f"AND ts >= '{_qdb_time(start)}' AND ts < '{_qdb_time(end)}' ORDER BY ts, event_seq")
        for r in rows:
            r["ts"] = _utc(r["ts"]) if r.get("ts") else None
        return rows

    def symbols(self, start, end):
        rows = self.run(
            "SELECT broker, account, symbol_id, count() AS events, max(ts) AS last_seen FROM ct_depth "
            f"WHERE ts >= '{_qdb_time(start)}' AND ts < '{_qdb_time(end)}' "
            "ORDER BY broker, account, symbol_id")
        return [{"broker": r["broker"], "ctidTraderAccountId": r["account"], "symbolId": r["symbol_id"],
                 "events": r.get("events"), "last_seen": _iso_or_none(r.get("last_seen"))}
                for r in rows]

    def _where(self, account, symbol_id):
        a, s = _digits(account, "account"), _digits(symbol_id, "symbol_id")
        return f"account = '{a}' AND symbol_id = '{s}'"

    def latest_book(self, account, symbol_id, since):
        """The newest two-sided row at or after `since` (queries.latest_book's shape), or None."""
        t0 = _qdb_time(since)
        rows = self.run(
            "SELECT ts, best_bid, best_ask, total_bid, total_ask, bids, asks FROM ct_depth "
            f"WHERE {self._where(account, symbol_id)} AND ts >= '{t0}' "
            "AND best_bid IS NOT NULL AND best_ask IS NOT NULL ORDER BY ts DESC LIMIT 1")
        return _book_row(rows[0]) if rows else None

    def recent(self, account, symbol_id, limit, since):
        """The newest `limit` rows at or after `since`, newest first (queries.recent_ticks' shape)."""
        t0, n = _qdb_time(since), int(limit)
        rows = self.run(
            "SELECT ts, event_seq, best_bid, best_ask, total_bid, total_ask FROM ct_depth "
            f"WHERE {self._where(account, symbol_id)} AND ts >= '{t0}' "
            f"ORDER BY ts DESC, event_seq DESC LIMIT {n}")
        return [_tick_row(r) for r in rows]

    def hour_counts(self, account, symbol_id, start, end):
        """Rows per hour of day (UTC) in [start, end) (queries.activity's shape)."""
        t0, t1 = _qdb_time(start), _qdb_time(end)
        rows = self.run(
            "SELECT hour(ts) AS hour, count() AS events FROM ct_depth "
            f"WHERE {self._where(account, symbol_id)} AND ts >= '{t0}' AND ts < '{t1}' ORDER BY hour")
        return [{"hour": int(r["hour"]), "events": int(r["events"])} for r in rows]

    def day_counts(self, account, symbol_id, start, end):
        """Rows per UTC day in [start, end) (queries.activity_days' shape; day an aware datetime)."""
        t0, t1 = _qdb_time(start), _qdb_time(end)
        rows = self.run(
            "SELECT timestamp_floor('d', ts) AS day, count() AS events FROM ct_depth "
            f"WHERE {self._where(account, symbol_id)} AND ts >= '{t0}' AND ts < '{t1}' ORDER BY day")
        return [{"day": _utc(r["day"]), "events": int(r["events"])} for r in rows]

    def first_tick(self):
        rows = self.run("SELECT min(ts) AS first_tick FROM ct_depth")
        return _utc(rows[0]["first_tick"]) if rows and rows[0].get("first_tick") else None

    def newest_tick(self, account, symbol_id, since):
        """Newest ts of one instrument at or after `since` (None when it has no row that recent)."""
        rows = self.run(
            f"SELECT max(ts) AS newest FROM ct_depth WHERE account = '{_digits(account, 'account')}' "
            f"AND symbol_id = '{_digits(symbol_id, 'symbol_id')}' AND ts >= '{_qdb_time(since)}'")
        return _utc(rows[0]["newest"]) if rows and rows[0].get("newest") else None


# --- Fabric (history) -----------------------------------------------------------------

def _fabric_connect(attempts=3):
    """One autocommit mssql-python connection, with the fabric_sink retry policy (few attempts: cron callers)."""
    repo = str(Path(__file__).resolve().parent.parent)
    if repo not in sys.path:
        sys.path.append(repo)
    import mssql_python  # noqa: F401  (ImportError here: no Fabric client in this environment)
    from tools.fabric_sink import config as fabric_config
    from tools.fabric_sink.db import retry
    conf = fabric_config.load_config()
    return retry(lambda: fabric_config.connect(conf, autocommit=True),
                 attempts=attempts, base=1.0, cap=10.0, what="fabric connect")


class FabricDepth(DepthSource):
    """`market.ct_depth` over SQL (naive UTC datetime2 columns)."""
    name = "fabric"

    def __init__(self, connect=None):
        self._connect = connect or _fabric_connect
        self._conn = None

    def _query(self, sql, params=()):
        if self._conn is None:
            self._conn = self._connect()
        cur = self._conn.cursor()
        try:
            cur.execute(sql, params)
            return [tuple(r) for r in cur.fetchall()]
        finally:
            cur.close()

    @staticmethod
    def _naive(moment):
        return moment.astimezone(timezone.utc).replace(tzinfo=None)

    def raw_rows(self, account, symbol_id, start, end):
        rows = self._query(
            f"SELECT {', '.join(FIELDS)} FROM market.ct_depth "
            "WHERE account = ? AND symbol_id = ? AND ts >= ? AND ts < ? ORDER BY ts, event_seq",
            (str(account), str(symbol_id), self._naive(start), self._naive(end)))
        out = []
        for row in rows:
            r = dict(zip(FIELDS, row))
            r["ts"] = _utc(r["ts"]) if r["ts"] is not None else None
            out.append(r)
        return out

    def symbols(self, start, end):
        rows = self._query(
            "SELECT broker, account, symbol_id, COUNT(*) AS events, MAX(ts) AS last_seen FROM market.ct_depth "
            "WHERE ts >= ? AND ts < ? GROUP BY broker, account, symbol_id ORDER BY broker, account, symbol_id",
            (self._naive(start), self._naive(end)))
        return [{"broker": r[0], "ctidTraderAccountId": r[1], "symbolId": r[2]} for r in rows]

    def first_tick(self):
        rows = self._query("SELECT MIN(ts) FROM market.ct_depth")
        return _utc(rows[0][0]) if rows and rows[0][0] is not None else None

    # Per-stream reads below filter on the leading primary-key columns (account, symbol_id, ts): index seeks.
    _STREAM = "account = ? AND symbol_id = ?"

    def _args(self, account, symbol_id, *moments):
        return (str(account), str(symbol_id)) + tuple(self._naive(m) for m in moments)

    def newest_tick(self, account, symbol_id, since):
        rows = self._query(f"SELECT MAX(ts) FROM market.ct_depth WHERE {self._STREAM} AND ts >= ?",
                           self._args(account, symbol_id, since))
        return _utc(rows[0][0]) if rows and rows[0][0] is not None else None

    def latest_book(self, account, symbol_id, since):
        rows = self._query(
            "SELECT TOP 1 ts, best_bid, best_ask, total_bid, total_ask, bids, asks FROM market.ct_depth "
            f"WHERE {self._STREAM} AND ts >= ? AND best_bid IS NOT NULL AND best_ask IS NOT NULL "
            "ORDER BY ts DESC, event_seq DESC", self._args(account, symbol_id, since))
        cols = ("ts", "best_bid", "best_ask", "total_bid", "total_ask", "bids", "asks")
        return _book_row(dict(zip(cols, rows[0]))) if rows else None

    def recent(self, account, symbol_id, limit, since):
        rows = self._query(
            f"SELECT TOP {int(limit)} ts, event_seq, best_bid, best_ask, total_bid, total_ask FROM market.ct_depth "
            f"WHERE {self._STREAM} AND ts >= ? ORDER BY ts DESC, event_seq DESC", self._args(account, symbol_id, since))
        cols = ("ts", "event_seq", "best_bid", "best_ask", "total_bid", "total_ask")
        return [_tick_row(dict(zip(cols, r))) for r in rows]

    def hour_counts(self, account, symbol_id, start, end):
        rows = self._query(
            "SELECT DATEPART(hour, ts), COUNT_BIG(1) FROM market.ct_depth "
            f"WHERE {self._STREAM} AND ts >= ? AND ts < ? GROUP BY DATEPART(hour, ts) ORDER BY 1",
            self._args(account, symbol_id, start, end))
        return [{"hour": int(h), "events": int(n)} for h, n in rows]

    def day_counts(self, account, symbol_id, start, end):
        rows = self._query(
            "SELECT CAST(ts AS date), COUNT_BIG(1) FROM market.ct_depth "
            f"WHERE {self._STREAM} AND ts >= ? AND ts < ? GROUP BY CAST(ts AS date) ORDER BY 1",
            self._args(account, symbol_id, start, end))
        return [{"day": datetime(d.year, d.month, d.day, tzinfo=timezone.utc), "events": int(n)} for d, n in rows]


# --- QuestDB + Fabric, no Kusto (WEBAPP_RAW_SOURCE=platform) ---------------------------------

class PlatformDepth:
    """Every cTrader read of the webapp from the data platform: QuestDB `ct_depth` when the request lies inside
    its horizon, Fabric `market.ct_depth` otherwise and when QuestDB fails. Windows keep Kusto's semantics:
    anchored on the instrument's newest row (queries._window: `> end - minutes and <= end`), looked up at most
    ANCHOR_DAYS back."""

    ANCHOR_DAYS = 30            # queries.ANCHOR_LOOKBACK
    SYMBOL_DAYS = 7             # queries.SYMBOL_LOOKBACK

    def __init__(self, qdb, fabric, now=None, log=None):
        self.qdb = qdb
        self.fabric = fabric
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._log = log or (lambda msg: None)

    def _horizon(self):
        return self._now() - timedelta(hours=QUESTDB_HORIZON_HOURS)

    def _try_qdb(self, what, fn):
        try:
            return fn()
        except DepthSourceError as exc:
            self._log(f"QuestDB {what} failed, reading Fabric: {exc}")
            return None

    def _read(self, store, what, fn):
        """fn(store); a QuestDB failure is retried on Fabric."""
        if store is self.qdb:
            out = self._try_qdb(what, lambda: fn(self.qdb))
            if out is not None:
                return out
        return fn(self.fabric)

    def window(self, account, symbol_id, minutes):
        """(store, start, end) of the instrument's trailing `minutes`; (None, None, None) without a row in the
        anchor lookback. QuestDB only when the whole window lies inside its horizon."""
        now = self._now()
        since = self._horizon() + timedelta(minutes=minutes)
        one = timedelta(microseconds=1)
        if since <= now:
            newest = self._try_qdb("newest", lambda: self.qdb.newest_tick(account, symbol_id, since))
            if newest is not None:
                return self.qdb, newest - timedelta(minutes=minutes) + one, newest + one
        newest = self.fabric.newest_tick(account, symbol_id, now - timedelta(days=self.ANCHOR_DAYS))
        if newest is None:
            return None, None, None
        return self.fabric, newest - timedelta(minutes=minutes) + one, newest + one

    def series(self, account, symbol_id, minutes, bin_seconds):
        store, a, b = self.window(account, symbol_id, minutes)
        if store is None:
            return []
        return self._read(store, "series", lambda s: s.series(account, symbol_id, a, b, bin_seconds))

    def ticks(self, account, symbol_id, minutes):
        store, a, b = self.window(account, symbol_id, minutes)
        if store is None:
            return []
        return self._read(store, "ticks", lambda s: s.ticks(account, symbol_id, a, b))

    def activity(self, account, symbol_id, days):
        store, a, b = self.window(account, symbol_id, days * 1440)
        if store is None:
            return []
        return self._read(store, "activity", lambda s: s.hour_counts(account, symbol_id, a, b))

    def activity_days(self, account, symbol_id, days):
        now = self._now()
        start = now - timedelta(days=days)
        store = self.qdb if start >= self._horizon() else self.fabric
        end = now + timedelta(seconds=1)
        return self._read(store, "activity_days", lambda s: s.day_counts(account, symbol_id, start, end))

    def _latest(self, what, call):
        """call(store, since): QuestDB over its horizon first, then Fabric over the anchor lookback."""
        got = self._try_qdb(what, lambda: call(self.qdb, self._horizon()))
        if got:
            return got
        return call(self.fabric, self._now() - timedelta(days=self.ANCHOR_DAYS))

    def book(self, account, symbol_id):
        return self._latest("book", lambda s, since: s.latest_book(account, symbol_id, since))

    def recent(self, account, symbol_id, limit):
        return self._latest("recent", lambda s, since: s.recent(account, symbol_id, limit, since)) or []

    def symbols(self, catalogue=()):
        """Streams with a QuestDB row inside its horizon, plus each catalogue (broker, account, symbol id) whose
        newest Fabric row is younger than SYMBOL_DAYS (a stream QuestDB has aged out, e.g. gold over a weekend,
        or a retired collector's last week). Rows: broker, ctidTraderAccountId, symbolId, events, last_seen."""
        now = self._now()
        out = self._try_qdb("symbols", lambda: self.qdb.symbols(self._horizon(), now + timedelta(seconds=1))) or []
        seen = {(str(r["ctidTraderAccountId"]), str(r["symbolId"])) for r in out}
        for broker, account, symbol_id in catalogue:
            key = (str(account), str(symbol_id))
            if key in seen or not (_DIGITS.match(key[0]) and _DIGITS.match(key[1])):
                continue
            newest = self.fabric.newest_tick(key[0], key[1], now - timedelta(days=self.SYMBOL_DAYS))
            if newest is not None:
                out.append({"broker": broker, "ctidTraderAccountId": key[0], "symbolId": key[1],
                            "events": None, "last_seen": newest.isoformat()})
                seen.add(key)
        return out


def make_source(name, url=None):
    """None for the default Kusto path, else a DepthSource."""
    name = (name or "kusto").strip().lower()
    if name not in SOURCES:
        raise DepthSourceError(f"unknown source {name!r}; choose one of {', '.join(SOURCES)}")
    if name == "questdb":
        return QuestDepth(url)
    if name == "fabric":
        return FabricDepth()
    return None


def make_platform(url=None, log=None):
    """The webapp's no-Kusto reader (WEBAPP_RAW_SOURCE=platform): QuestDB + Fabric (connects on first use)."""
    return PlatformDepth(QuestDepth(url), FabricDepth(), log=log)
