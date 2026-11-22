"""Market data from the local QuestDB Binance tables ([data] source = "questdb_binance", DESIGN.md section 4).

The instance trades a cTrader symbol (orders, quotes, stops: unchanged) but computes its bars and features from
a Binance USD-M symbol collected by `binance-collector@<SYMBOL>` into QuestDB (binance_collector/SCHEMA.md).
It is the first user of the "bot reads QuestDB" pattern of docs/DATA_PLATFORM.md section 3.4 (P6): the same
KqlFetch shape (buckets + watermark per symbolId), the same slot timer, stream_state and window_gaps gates in
the runner, and a pure-Python reference of the bucketing (`reference_rows`) that the tests and `data-check
--verify` compare against.

Bucket mapping (Binance bn_book_ticker -> types.Bucket), per 10 s bin of `ts` (Binance transaction time T):
  best_bid / best_ask  bid_px / ask_px of the bin's last row, as integers x 100000 (rounded; the tick is 0.1)
  events               number of bn_book_ticker rows in the bin (top-of-book updates)
  source               "bn"
"Last row" is the row with the greatest update_id. update_id is Binance's order-book sequence: strictly
increasing with ts (verified on the live table: 0 inversions, 0 duplicates in 110 k rows), so it is the
reference's (ts, seq) order with seq = update_id, and it has no millisecond ties. The bucketing is done in
QuestDB (one row per bin: count() and max(update_id), joined back to that row) because the raw table holds
~700 rows/s for BTCUSDT; the result is exact, not QuestDB's `last()` (whose order among equal timestamps is
not guaranteed, DATA_PLATFORM 3.4).

Watermark: the newest `ts` of the symbol (no upper bound). A row stamped at/after the slot end proves every row
before it is in: one collector process writes one symbol in receive order (one WAL writer).

Several symbols: an instance with [data] binance_symbols = {BTCUSD = "BTCUSDT", ETHUSD = "ETHUSDT"} reads each
cTrader symbolId from its own Binance symbol (one set of queries per symbol, run in parallel worker threads); the
result is one QdbFetch with buckets and watermark per symbolId, so the runner's per-symbol freshness and gap gates
apply unchanged.

Network I/O (HTTP /exec, blocking) runs in the reactor thread pool; tests inject a reader. No credentials.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Mapping, Optional

from twisted.internet import defer

from .kql_source import BUCKET_MS, KqlFetch
from .types import Bucket

log = logging.getLogger(__name__)

SOURCE = "bn"                      # Bucket.source of these buckets (exact: bars.EXACT_SOURCES)
TABLE = "bn_book_ticker"
PRICE_SCALE = 100_000
CHUNK_MS = 3_600_000               # one query per hour of history (<= 360 rows back, a few s of QuestDB time)
# QuestDB keeps <= 48 h (copy of dataplane.p9.QDB_RETENTION_HOURS; the bot venv cannot import dataplane);
# older than this is "no row"
WATERMARK_LOOKBACK_MS = 48 * 3_600_000
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")


class QdbError(Exception):
    """QuestDB configuration or query failure."""


def _iso(ms: int) -> str:
    d = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}000Z"


def _ms(v) -> Optional[int]:
    """QuestDB timestamp (ISO text from /exec, or epoch micros) -> epoch ms."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v) // 1000
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


def to_int_price(v) -> Optional[int]:
    if v is None:
        return None
    f = float(v)
    if f != f or f <= 0:
        return None
    return int(round(f * PRICE_SCALE))


# ---- queries -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class QdbRequest:
    """Buckets of one Binance symbol with start in [from_ms, to_ms), for cTrader `symbol_ids` (one id)."""
    symbol: str
    symbol_ids: tuple
    from_ms: int
    to_ms: int

    @property
    def account(self) -> str:       # what runner log lines print as the stream owner
        return f"binance:{self.symbol}"

    def check(self) -> None:
        if not _SYMBOL_RE.match(self.symbol):
            raise QdbError(f"binance symbol must be A-Z/0-9, got {self.symbol!r}")
        if self.from_ms % BUCKET_MS:
            raise QdbError("from_ms must be on a 10 s boundary")

    def bucket_query(self, from_ms: int, to_ms: int) -> str:
        """One row per non-empty 10 s bin in [from_ms, to_ms): bucket, n, bid_px, ask_px of max(update_id)."""
        self.check()
        rng = f"symbol = '{self.symbol}' AND ts >= '{_iso(from_ms)}' AND ts < '{_iso(to_ms)}'"
        return (f"WITH r AS (SELECT ts, update_id, bid_px, ask_px FROM {TABLE} WHERE {rng}), "
                f"s AS (SELECT timestamp_floor('10s', ts) bucket, count() n, max(update_id) mu FROM r) "
                f"SELECT s.bucket, s.n, r.update_id, r.ts last_ts, r.bid_px, r.ask_px "
                f"FROM s JOIN r ON s.mu = r.update_id ORDER BY s.bucket")

    def watermark_query(self) -> str:
        self.check()
        return (f"SELECT max(ts) wm FROM {TABLE} WHERE symbol = '{self.symbol}' "
                f"AND ts >= '{_iso(self.from_ms - WATERMARK_LOOKBACK_MS)}'")

    def first_query(self) -> str:
        """Oldest row of the symbol still in QuestDB (collector start, or the TTL horizon)."""
        self.check()
        return f"SELECT ts FROM {TABLE} WHERE symbol = '{self.symbol}' LIMIT 1"

    def raw_query(self) -> str:
        """Raw rows of [from_ms, to_ms) for reference_rows (data-check --verify; short windows only)."""
        self.check()
        return (f"SELECT ts, update_id, bid_px, ask_px FROM {TABLE} WHERE symbol = '{self.symbol}' "
                f"AND ts >= '{_iso(self.from_ms)}' AND ts < '{_iso(self.to_ms)}'")

    def chunks(self) -> list[tuple[int, int]]:
        out, a = [], self.from_ms
        while a < self.to_ms:
            b = min(self.to_ms, (a // CHUNK_MS + 1) * CHUNK_MS)
            out.append((a, b))
            a = b
        return out


# ---- result ------------------------------------------------------------------------------------

def parse_buckets(request: QdbRequest, rows: Iterable[Mapping]) -> list[Bucket]:
    """Bucket rows of bucket_query -> Buckets (one per bin; a duplicated join row keeps the later one)."""
    sid = request.symbol_ids[0]
    by: dict[int, tuple] = {}
    for r in rows:
        start = _ms(r["bucket"])
        last = _ms(r.get("last_ts"))
        if start is None or not request.from_ms <= start < request.to_ms:
            continue
        if last is not None and last - last % BUCKET_MS != start:
            raise QdbError(f"bucket {start} holds a row stamped {last}: misaligned bucketing")
        key = (last or 0, int(r.get("update_id") or 0))
        if start not in by or key > by[start][0]:
            by[start] = (key, Bucket(sid, start, to_int_price(r["bid_px"]), to_int_price(r["ask_px"]),
                                     int(r["n"]), SOURCE))
    return [by[k][1] for k in sorted(by)]


def reference_rows(request: QdbRequest, events: Iterable[Mapping]) -> list[Bucket]:
    """What bucket_query + parse_buckets return, computed in Python from raw rows (tests, --verify).

    events: dicts with ts_ms, update_id, bid_px, ask_px (display units), one per bn_book_ticker row.
    Same rule as kql_source.reference_rows: per bin the row with the greatest (ts, seq), seq = update_id,
    and the row count."""
    sid = request.symbol_ids[0]
    held: dict[int, tuple] = {}
    counts: dict[int, int] = {}
    for e in events:
        ts = int(e["ts_ms"])
        if not request.from_ms <= ts < request.to_ms:
            continue
        start = ts - ts % BUCKET_MS
        counts[start] = counts.get(start, 0) + 1
        k = (ts, int(e.get("update_id") or 0))
        if start not in held or k > held[start][0]:
            held[start] = (k, e.get("bid_px"), e.get("ask_px"))
    return [Bucket(sid, s, to_int_price(held[s][1]), to_int_price(held[s][2]), counts[s], SOURCE)
            for s in sorted(held)]


@dataclass
class QdbFetch(KqlFetch):
    """KqlFetch (buckets, watermark per symbolId) plus the oldest row QuestDB still holds for the symbol."""
    data_start_ms: Optional[int] = None      # several symbols: the latest of the symbols' starts (conservative)
    accounts: dict = field(default_factory=dict)   # symbolId -> "binance:<SYMBOL>" (log label per stream)


# ---- access ------------------------------------------------------------------------------------

class QuestDBReader:
    """Blocking HTTP /exec reader (stdlib only). Call from a worker thread."""

    def __init__(self, url: str = "http://127.0.0.1:9000", timeout_s: float = 10.0):
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s

    def run(self, query: str, timeout_s: Optional[float] = None) -> list[dict]:
        u = f"{self.url}/exec?" + urllib.parse.urlencode({"query": query})
        try:
            with urllib.request.urlopen(u, timeout=timeout_s or self.timeout_s) as fh:
                d = json.load(fh)
        except Exception as exc:
            raise QdbError(f"QuestDB {type(exc).__name__}: {str(exc)[:200]}") from None
        if "error" in d:
            raise QdbError(f"QuestDB: {str(d['error'])[:300]}")
        cols = [c["name"] for c in d.get("columns", [])]
        return [dict(zip(cols, row)) for row in d.get("dataset", [])]


def fetch_blocking(reader, request: QdbRequest, timeout_s: Optional[float] = None) -> QdbFetch:
    """Buckets (chunked by hour, so memory stays at one hour of result rows), watermark and data start."""
    sid = request.symbol_ids[0]
    out = QdbFetch(request, {sid: []}, {sid: None})
    for a, b in request.chunks():
        sub = QdbRequest(request.symbol, request.symbol_ids, a, b)
        out.buckets[sid].extend(parse_buckets(sub, reader.run(request.bucket_query(a, b), timeout_s)))
    wm = reader.run(request.watermark_query(), timeout_s)
    out.watermark[sid] = _ms(wm[0].get("wm")) if wm else None
    first = reader.run(request.first_query(), timeout_s)
    out.data_start_ms = _ms(first[0]["ts"]) if first else None
    return out


def _thread(fn, *args):
    from twisted.internet import threads
    return threads.deferToThread(fn, *args)


class QdbBinanceSource:
    """fetch(symbol_ids, from_ms, to_ms) -> Deferred[QdbFetch], the KqlSource interface.

    One Binance symbol per cTrader symbolId. Single-symbol form (data.binance_symbol): `symbol` serves the one
    id asked for. Multi-symbol form (data.binance_symbols): `by_id` maps each cTrader symbolId to its Binance
    symbol. Failures (network, QuestDB error, timeout) of any symbol fail the Deferred."""

    name = "qdb"

    def __init__(self, symbol: Optional[str] = None, url: str = "http://127.0.0.1:9000", reader=None,
                 timeout_s: float = 10.0, reactor=None, defer_fn: Callable = _thread,
                 by_id: Optional[Mapping[int, str]] = None):
        self.symbol = symbol
        self.by_id = {int(k): v for k, v in by_id.items()} if by_id else None
        self._reader = reader or QuestDBReader(url, timeout_s)
        self.timeout_s = timeout_s
        self._reactor = reactor
        self._defer = defer_fn
        self.calls = 0

    @classmethod
    def from_settings(cls, settings, reactor=None, names: Optional[Mapping[int, str]] = None) -> "QdbBinanceSource":
        """names: symbolId -> cTrader symbol name (the runner's resolved specs); needed for binance_symbols."""
        by_id = None
        if settings.data_binance_symbols:
            m = settings.binance_map()
            by_id = {int(sid): m[n] for sid, n in (names or {}).items() if n in m}
        return cls(settings.data_binance_symbol, settings.data_qdb_url, timeout_s=settings.data_timeout_s,
                   reactor=reactor, by_id=by_id)

    def fetch(self, symbol_ids, from_ms: int, to_ms: int, timeout_s: Optional[float] = None) -> defer.Deferred:
        self.calls += 1
        ids = tuple(sorted(int(s) for s in symbol_ids))
        if self.by_id is None:
            if len(ids) != 1 or not self.symbol:
                return defer.fail(QdbError(f"questdb_binance maps one Binance symbol to one cTrader symbol, "
                                           f"got {ids}"))
            pairs = [(ids[0], self.symbol)]
        else:
            missing = [i for i in ids if i not in self.by_id]
            if missing or not ids:
                return defer.fail(QdbError(f"questdb_binance has no Binance symbol for symbolId {missing or ids}"))
            pairs = [(i, self.by_id[i]) for i in ids]
        from_ms = int(from_ms) - int(from_ms) % BUCKET_MS
        reqs = [QdbRequest(b, (i,), from_ms, int(to_ms)) for i, b in pairs]
        t = self.timeout_s if timeout_s is None else timeout_s
        ds = [defer.maybeDeferred(self._defer, fetch_blocking, self._reader, r, t) for r in reqs]
        d = defer.gatherResults(ds, consumeErrors=True) if len(ds) > 1 else ds[0].addCallback(lambda r: [r])
        d.addErrback(_unwrap)
        d.addCallback(_merge, reqs[0])
        if self._reactor is not None and t and not d.called:
            # the whole fetch (hour chunks + watermark): one timeout per chunk plus one (symbols run in parallel)
            d.addTimeout(t * (len(reqs[0].chunks()) + 2), self._reactor)
        return d


def _unwrap(f):
    if f.check(defer.FirstError):
        return f.value.subFailure
    return f


def _merge(fetches: list, first_req: QdbRequest) -> QdbFetch:
    if len(fetches) == 1:
        out = fetches[0]
        out.accounts = {out.request.symbol_ids[0]: out.request.account}
        return out
    buckets, wm, accounts, starts = {}, {}, {}, []
    for f in fetches:
        sid = f.request.symbol_ids[0]
        buckets[sid], wm[sid], accounts[sid] = f.buckets[sid], f.watermark[sid], f.request.account
        if f.data_start_ms is not None:
            starts.append(f.data_start_ms)
    return QdbFetch(first_req, buckets, wm, max(starts) if starts else None, accounts)
