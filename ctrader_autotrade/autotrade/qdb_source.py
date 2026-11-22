"""Market data from the local QuestDB table ct_depth ([data] source = "questdb" | "auto", shadow = "questdb";
DESIGN.md section 4, docs/DATA_PLATFORM.md P6).

Since P5 the ctrader-collector@ units publish every depth event twice (SINK=both): Event Hub -> Kusto agg_dom
(what kql_source reads) and the bus -> dataplane qdb-writer -> QuestDB ct_depth (rows.questdb.DDL: PARTITION
BY HOUR, TTL 47 HOURS, DEDUP on (ts, account, symbol_id, event_seq); prices are the raw x 1e5 doubles of
agg_dom; ts = the event stamp = agg_dom.timestamp). This module builds the SAME 10 s buckets from ct_depth:

  per (symbol_id, 10 s bin of ts): best_bid / best_ask of the row with the greatest (ts, event_seq) and the
  row count. That is kql_source's rule ("latest stamp wins, ties to the greater eventSeq"), and the parity
  check recomputes the QuestDB buckets with kql_source.reference_rows itself.

QuestDB bins the rows (count() and max(ts) per bin, joined back to the rows stamped max(ts)); ties at max(ts)
come back as several join rows and parse_buckets keeps the greatest event_seq. No last() (its order among
equal timestamps is not guaranteed). One query per hour of history.

Watermark: newest ts per stream (48 h lookback: QuestDB holds no more). The account horizon (oldest row of the
account) is the start of what QuestDB can answer; buckets before it come from KQL ("auto") or are flagged as
missing history (data_start_ms, "questdb").

Sources (fetch(symbol_ids, from_ms, to_ms, timeout_s) -> Deferred[KqlFetch-compatible], as KqlSource):
  QdbSource   ct_depth only (source = "questdb"); data_start_ms = the horizon when it is inside the window.
  AutoSource  source = "auto": QuestDB for what it holds, KQL for history before its horizon, and KQL per
              stream when QuestDB errors, or is stale / has a gap that KQL fills. Every result says which
              store served each stream (used, why).
Bucket.source is "qdb" (exact, bars.EXACT_SOURCES); KQL buckets keep "kql".

compare() is the bucket-by-bucket parity of the shadow mode (runner) and of "autotrade qdb-check".
Blocking HTTP /exec reads run in the reactor thread pool; tests inject readers. No credentials here.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Mapping, Optional

from twisted.internet import defer

from .kql_source import (BUCKET_MS, KqlFetch, KqlRequest, _price, parse_result, reference_rows,
                         window_gaps)
from .qdb_binance_source import QdbError, QuestDBReader
from .types import Bucket

log = logging.getLogger(__name__)

SOURCE = "qdb"                     # Bucket.source of ct_depth buckets (exact)
TABLE = "ct_depth"
CHUNK_MS = 3_600_000               # one bucket query per hour of history
# QuestDB's hot-store horizon is dataplane.p9.QDB_RETENTION_HOURS = 48 (TTL 47 HOURS, owner decision 2026-11-21). The
# bot venv cannot import dataplane, so the numbers below are copies; dataplane/tests/test_p9.py keeps them in step.
WATERMARK_LOOKBACK_MS = 48 * 3_600_000  # ct_depth keeps <= 48 h
RETENTION_H = 46.0                 # what a warm-up may count on: TTL 47 h minus a partition hour of slack
TTL_SLACK_MS = 3_600_000           # auto: near the TTL horizon the oldest hour goes to KQL (a partition may
                                   # be dropped while the warm-up reads it)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _iso(ms: int) -> str:
    d = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}000Z"


def _us(v) -> Optional[int]:
    """QuestDB timestamp (ISO text from /exec, or epoch micros) -> epoch microseconds, exact (no float)."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return (d - _EPOCH) // timedelta(microseconds=1)


def _ms(v) -> Optional[int]:
    u = _us(v)
    return None if u is None else u // 1000


def ceil_bucket(ms: int) -> int:
    return -(-ms // BUCKET_MS) * BUCKET_MS


# ---- queries -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class CtRequest:
    """Buckets of `symbol_ids` (account `account`) with start in [from_ms, to_ms) from ct_depth."""
    account: str
    symbol_ids: tuple
    from_ms: int
    to_ms: int
    table: str = TABLE

    def check(self) -> None:
        if not _TABLE_RE.match(self.table):
            raise QdbError("table must be a plain name")
        if not str(self.account).isdigit() or not self.symbol_ids:
            raise QdbError("account and symbol ids must be digits")
        if self.from_ms % BUCKET_MS:
            raise QdbError("from_ms must be on a 10 s boundary")

    def _streams(self) -> str:
        ids = ", ".join(f"'{int(s)}'" for s in self.symbol_ids)
        return f"account = '{int(self.account)}' AND symbol_id IN ({ids})"

    def bucket_query(self, a: int, b: int) -> str:
        """One row per (stream, non-empty bin, row stamped at the bin's max ts) in [a, b)."""
        self.check()
        return (f"WITH r AS (SELECT ts, symbol_id, event_seq, best_bid, best_ask FROM {self.table} "
                f"WHERE {self._streams()} AND ts >= '{_iso(a)}' AND ts < '{_iso(b)}'), "
                f"s AS (SELECT symbol_id, timestamp_floor('10s', ts) bucket, count() n, max(ts) mt FROM r) "
                f"SELECT s.symbol_id, s.bucket, s.n, r.ts last_ts, r.event_seq, r.best_bid, r.best_ask "
                f"FROM s JOIN r ON s.symbol_id = r.symbol_id AND s.mt = r.ts ORDER BY s.symbol_id, s.bucket")

    def watermark_query(self) -> str:
        self.check()
        return (f"SELECT symbol_id, max(ts) wm FROM {self.table} WHERE {self._streams()} "
                f"AND ts >= '{_iso(self.from_ms - WATERMARK_LOOKBACK_MS)}'")

    def horizon_query(self) -> str:
        """Oldest row of the account: where QuestDB's copy starts (bus start, later the TTL horizon)."""
        if not _TABLE_RE.match(self.table) or not str(self.account).isdigit():
            raise QdbError("account must be digits")
        return f"SELECT ts FROM {self.table} WHERE account = '{int(self.account)}' LIMIT 1"

    def raw_query(self, a: int, b: int) -> str:
        """Raw rows of [a, b) (verification only)."""
        self.check()
        return (f"SELECT ts, symbol_id, event_seq, best_bid, best_ask FROM {self.table} "
                f"WHERE {self._streams()} AND ts >= '{_iso(a)}' AND ts < '{_iso(b)}'")

    def chunks(self) -> list[tuple[int, int]]:
        out, a = [], self.from_ms
        while a < self.to_ms:
            b = min(self.to_ms, (a // CHUNK_MS + 1) * CHUNK_MS)
            out.append((a, b))
            a = b
        return out

    def sub(self, a: int, b: int) -> "CtRequest":
        return CtRequest(self.account, self.symbol_ids, a, b, self.table)


# ---- result ------------------------------------------------------------------------------------

@dataclass
class QdbFetch(KqlFetch):
    """KqlFetch (buckets, watermark per symbolId; request has account / from_ms / to_ms) plus:
    data_start_ms  history before it is missing (None = the whole window is covered)
    horizon_ms     oldest ct_depth row of the account (None = unknown / QuestDB not read)
    used / why     per symbolId: the store that served it ("qdb", "kql", "kql+qdb") and why ("" = as planned)"""
    data_start_ms: Optional[int] = None
    horizon_ms: Optional[int] = None
    used: dict = field(default_factory=dict)
    why: dict = field(default_factory=dict)


def parse_buckets(req: CtRequest, rows: Iterable[Mapping]) -> dict[int, list[Bucket]]:
    """bucket_query rows -> {sid: [Bucket]}; of several rows per bin (equal max ts) the greatest event_seq wins."""
    by: dict[tuple[int, int], tuple] = {}
    ids = set(int(s) for s in req.symbol_ids)
    for r in rows:
        sid = int(r["symbol_id"])
        start = _ms(r["bucket"])
        last = _us(r.get("last_ts"))
        if sid not in ids or start is None or not req.from_ms <= start < req.to_ms:
            continue
        if last is not None and (last // 1000) - (last // 1000) % BUCKET_MS != start:
            raise QdbError(f"bucket {start} holds a row stamped {last // 1000}: misaligned bucketing")
        key = (last or 0, int(r.get("event_seq") or 0))
        if (sid, start) not in by or key > by[(sid, start)][0]:
            by[(sid, start)] = (key, Bucket(sid, start, _price(r["best_bid"]), _price(r["best_ask"]),
                                            int(r["n"]), SOURCE))
    out: dict[int, list[Bucket]] = {s: [] for s in ids}
    for (sid, start) in sorted(by):
        out[sid].append(by[(sid, start)][1])
    return out


def reference_buckets(req: CtRequest, raw: Iterable[Mapping]) -> dict[int, list[Bucket]]:
    """What bucket_query + parse_buckets must return, recomputed with kql_source.reference_rows (the KQL rule)
    from raw ct_depth rows (raw_query): the definition of identical semantics."""
    kreq = KqlRequest("ct_depth", str(req.account), tuple(req.symbol_ids), req.from_ms, req.to_ms)
    ev = [dict(symbol_id=int(r["symbol_id"]), ts_ms=_ms(r["ts"]), seq=r.get("event_seq"),
               best_bid=r.get("best_bid"), best_ask=r.get("best_ask")) for r in raw]
    res = parse_result(kreq, reference_rows(kreq, ev))
    return {s: [Bucket(b.symbol_id, b.start_ms, b.best_bid, b.best_ask, b.events, SOURCE) for b in bks]
            for s, bks in res.buckets.items()}


def account_horizon(reader, account: str, table: str = TABLE, timeout_s: Optional[float] = None) -> Optional[int]:
    rows = reader.run(CtRequest(str(account), (0,), 0, 0, table).horizon_query(), timeout_s)
    return _ms(rows[0]["ts"]) if rows and rows[0].get("ts") is not None else None


_UNSET = object()


def fetch_blocking(reader, req: CtRequest, timeout_s: Optional[float] = None, horizon_ms=_UNSET) -> QdbFetch:
    """Buckets (hour chunks), watermarks and the account horizon. data_start_ms = the first whole bucket at/after
    the horizon when that is after from_ms (bars whose window reaches before it are flagged), else None."""
    req.check()
    out = QdbFetch(req, {int(s): [] for s in req.symbol_ids}, {int(s): None for s in req.symbol_ids})
    for a, b in req.chunks():
        for sid, bks in parse_buckets(req.sub(a, b), reader.run(req.bucket_query(a, b), timeout_s)).items():
            out.buckets[sid].extend(bks)
    for r in reader.run(req.watermark_query(), timeout_s):
        sid = int(r["symbol_id"])
        if sid in out.watermark:
            out.watermark[sid] = _ms(r.get("wm"))
    if horizon_ms is _UNSET:
        horizon_ms = account_horizon(reader, req.account, req.table, timeout_s)
    out.horizon_ms = horizon_ms
    if horizon_ms is not None and ceil_bucket(horizon_ms) > req.from_ms:
        out.data_start_ms = ceil_bucket(horizon_ms)
    for sid in out.buckets:
        out.used[sid], out.why[sid] = "qdb", ""
    return out


# ---- parity --------------------------------------------------------------------------------------

def complete_until(wm: Optional[int], to_ms: int) -> Optional[int]:
    """End of the buckets a store surely has complete, given its watermark (rows arrive in order per stream):
    to_ms once a row at/after it is in, else the start of the bucket holding the watermark; None without rows."""
    if wm is None:
        return None
    if wm >= to_ms:
        return to_ms
    return wm - wm % BUCKET_MS


def parity_window(from_ms: int, to_ms: int, horizon_ms: Optional[int], wm_a: Optional[int],
                  wm_b: Optional[int]) -> tuple[int, int]:
    """[lo, hi) that both stores answer completely: from the first whole bucket QuestDB holds to where both are
    complete. A store without rows for the stream counts as complete up to to_ms (it has nothing to add); the
    comparison then shows the other store's buckets as only_* differences."""
    lo = from_ms if horizon_ms is None else max(from_ms, ceil_bucket(horizon_ms))
    ends = [c for c in (complete_until(wm_a, to_ms), complete_until(wm_b, to_ms)) if c is not None]
    hi = min(ends) if ends else to_ms
    return lo, max(lo, hi)


def _key(b: Bucket) -> tuple:
    return (b.start_ms, b.best_bid, b.best_ask, b.events)


def compare(primary: Iterable[Bucket], shadow: Iterable[Bucket], lo: int, hi: int, examples: int = 5) -> dict:
    """Bucket-by-bucket parity on [lo, hi) (Bucket.source is ignored). status "equal" | "differ" | "empty".
    n_price_differ: best bid/ask differ; n_events_only_differ: same book, other event count (e.g. a duplicate
    row in Kusto, which is at-least-once; ct_depth deduplicates)."""
    a = {b.start_ms: b for b in primary if lo <= b.start_ms < hi}
    s = {b.start_ms: b for b in shadow if lo <= b.start_ms < hi}
    both = sorted(set(a) & set(s))
    differ = [t for t in both if _key(a[t]) != _key(s[t])]
    only_a, only_s = sorted(set(a) - set(s)), sorted(set(s) - set(a))
    ex = []
    for t in sorted(differ + only_a + only_s)[:examples]:
        x, y = a.get(t), s.get(t)
        ex.append(dict(start_ms=t, primary=None if x is None else list(_key(x)[1:]),
                       shadow=None if y is None else list(_key(y)[1:])))
    price = sum(1 for t in differ if _key(a[t])[1:3] != _key(s[t])[1:3])
    status = ("empty" if not a and not s else
              "equal" if not differ and not only_a and not only_s else "differ")
    return dict(status=status, lo=lo, hi=hi, n_primary=len(a), n_shadow=len(s), n_equal=len(both) - len(differ),
                n_differ=len(differ), n_price_differ=price, n_events_only_differ=len(differ) - price,
                n_only_primary=len(only_a), n_only_shadow=len(only_s), examples=ex)


# ---- sources -------------------------------------------------------------------------------------

def _thread(fn, *args):
    from twisted.internet import threads
    return threads.deferToThread(fn, *args)


class QdbSource:
    """[data] source = "questdb" (and the shadow reader): ct_depth only. fetch() -> Deferred[QdbFetch]; failures
    (network, QuestDB error, timeout) fail the Deferred."""

    name = "qdb"

    def __init__(self, account: str, url: str = "http://127.0.0.1:9000", reader=None, timeout_s: float = 10.0,
                 reactor=None, defer_fn: Callable = _thread, table: str = TABLE):
        self.account = str(account)
        self.table = table
        self.reader = reader or QuestDBReader(url, timeout_s)
        self.timeout_s = timeout_s
        self._reactor = reactor
        self._defer = defer_fn
        self.calls = 0

    @classmethod
    def from_settings(cls, settings, reactor=None, account=None) -> "QdbSource":
        """account: the collection account ([signal] venue = "ctrader"); default the .env (execution) account."""
        acct = account if account is not None else (settings.secrets.account_id if settings.secrets else None)
        if acct is None:
            raise QdbError("no account id")
        return cls(str(acct), settings.data_qdb_url, timeout_s=settings.data_timeout_s, reactor=reactor)

    def request(self, symbol_ids, from_ms: int, to_ms: int) -> CtRequest:
        """from_ms is floored to a bucket boundary (a partial first bucket would overwrite a whole cached one)."""
        from_ms = int(from_ms) - int(from_ms) % BUCKET_MS
        return CtRequest(self.account, tuple(sorted(int(s) for s in symbol_ids)), from_ms, int(to_ms), self.table)

    def fetch(self, symbol_ids, from_ms: int, to_ms: int, timeout_s: Optional[float] = None) -> defer.Deferred:
        self.calls += 1
        req = self.request(symbol_ids, from_ms, to_ms)
        t = self.timeout_s if timeout_s is None else timeout_s
        d = defer.maybeDeferred(self._defer, fetch_blocking, self.reader, req, t)
        if self._reactor is not None and t and not d.called:
            d.addTimeout(t * (len(req.chunks()) + 2), self._reactor)   # per chunk, + watermark + horizon
        return d


def _newer(a: Optional[int], b: Optional[int]) -> bool:
    """a strictly newer than b (None = no row)."""
    return a is not None and (b is None or a > b)


def _kql_only(req: CtRequest, k, why: str) -> QdbFetch:
    ids = tuple(req.symbol_ids)
    out = QdbFetch(req, {s: list(k.buckets.get(s, [])) for s in ids}, {s: k.watermark.get(s) for s in ids})
    out.used = dict.fromkeys(ids, "kql")
    out.why = dict.fromkeys(ids, why)
    return out


def auto_blocking(qreader, kql_blocking: Callable, req: CtRequest, freshness_ms: float, gap_max_ms: float,
                  timeout_s: Optional[float] = None) -> QdbFetch:
    """[data] source = "auto", blocking (one worker thread). kql_blocking(symbol_ids, from_ms, to_ms) -> KqlFetch.

    1. QuestDB horizon H (oldest row of the account). split = the first whole bucket at/after H, plus
       TTL_SLACK_MS once H is the TTL horizon (older than RETENTION_H: its hour partition may be dropped while
       we read). [split, to) comes from QuestDB, [from, split) from KQL (warm-up beyond QuestDB's 47 h).
    2. QuestDB failing (or empty for the account): the whole window from KQL, why "qdb_error: ...".
    3. A stream whose QuestDB part is stale (watermark < to - freshness) or has a gap > gap_max is also read
       from KQL, in the same KQL query. KQL replaces QuestDB for that stream only if it has a newer watermark
       inside the window or more buckets (why "qdb_stale" / "qdb_gap"). No session calendar here: in a closed
       market neither store has more, and QuestDB stays.
    4. KQL failing for the history part: QuestDB only, data_start_ms = split (bars whose VAP window reaches
       before it get a NaN POC, as with a late data start). KQL failing when QuestDB failed too: raises."""
    ids = tuple(req.symbol_ids)
    try:
        horizon = account_horizon(qreader, req.account, req.table, timeout_s)
        if horizon is None:
            raise QdbError("ct_depth has no row for the account")
        slack = TTL_SLACK_MS if req.to_ms - horizon > RETENTION_H * 3600_000 else 0
        split = min(req.to_ms, max(req.from_ms, ceil_bucket(horizon + slack)))
        q = fetch_blocking(qreader, req.sub(split, req.to_ms), timeout_s, horizon_ms=horizon) \
            if split < req.to_ms else None
    except Exception as exc:
        why = f"qdb_error: {type(exc).__name__}: {str(exc)[:120]}"
        try:
            k = kql_blocking(ids, req.from_ms, req.to_ms)
        except Exception as kexc:
            raise QdbError(f"QuestDB {type(exc).__name__}: {str(exc)[:150]}; KQL fallback "
                           f"{type(kexc).__name__}: {str(kexc)[:150]}") from None
        return _kql_only(req, k, why)
    if q is None:                       # the whole window lies before what QuestDB holds
        out = _kql_only(req, kql_blocking(ids, req.from_ms, req.to_ms), "before the QuestDB horizon")
        out.horizon_ms = horizon
        return out
    suspect: dict[int, str] = {}
    for s in ids:
        wm = q.watermark.get(s)
        if wm is None or wm < req.to_ms - freshness_ms:
            suspect[s] = "qdb_stale"
        elif window_gaps((b.start_ms for b in q.buckets[s]), split, req.to_ms, gap_max_ms):
            suspect[s] = "qdb_gap"
    hist = req.from_ms < split
    k, kerr = None, ""
    if hist or suspect:
        try:
            k = kql_blocking(ids, req.from_ms, req.to_ms if suspect else split)
        except Exception as exc:
            kerr = f"{type(exc).__name__}: {str(exc)[:150]}"
    out = QdbFetch(req, {s: [] for s in ids}, {s: None for s in ids}, horizon_ms=horizon)
    for s in ids:
        qb, qwm = q.buckets[s], q.watermark.get(s)
        better = False
        if s in suspect and k is not None:
            kwm = k.watermark.get(s)
            kn = sum(1 for b in k.buckets.get(s, []) if b.start_ms >= split)
            better = (_newer(kwm, qwm) and kwm >= split) or kn > len(qb)
        if better:
            out.buckets[s] = list(k.buckets.get(s, []))
            out.watermark[s] = k.watermark.get(s)
            out.used[s], out.why[s] = "kql", suspect[s]
            continue
        old = [b for b in k.buckets.get(s, []) if b.start_ms < split] if (hist and k is not None) else []
        out.buckets[s] = old + list(qb)
        out.watermark[s] = qwm
        out.used[s] = "kql+qdb" if hist and k is not None else "qdb"
        why = ""
        if s in suspect:
            why = suspect[s] + (" (KQL has no more)" if k is not None else f" (KQL failed: {kerr})")
        if hist and k is None:
            why = (why + "; " if why else "") + f"kql_error: history before {_iso(split)} missing ({kerr})"
        out.why[s] = why
    if hist and k is None:
        out.data_start_ms = split
    return out


class AutoSource:
    """[data] source = "auto" (auto_blocking). One worker thread per fetch, under one timeout that covers the
    QuestDB chunks, watermark, horizon and one KQL query."""

    name = "auto"

    def __init__(self, qdb: QdbSource, kql, freshness_s: float = 15.0, gap_max_s: float = 60.0,
                 reactor=None, defer_fn: Callable = _thread):
        self.qdb = qdb
        self.kql = kql                      # KqlSource: its _blocking runs inside our worker thread
        self.freshness_ms = freshness_s * 1000
        self.gap_max_ms = gap_max_s * 1000
        self._reactor = reactor
        self._defer = defer_fn
        self.timeout_s = qdb.timeout_s
        self.calls = 0

    @classmethod
    def from_settings(cls, settings, reactor=None, account=None) -> "AutoSource":
        from .kql_source import KqlSource
        return cls(QdbSource.from_settings(settings, reactor=reactor, account=account),
                   KqlSource.from_settings(settings, reactor, account=account),
                   settings.data_freshness_s, settings.data_gap_max_s, reactor=reactor)

    def _kql_blocking(self, ids, from_ms: int, to_ms: int) -> KqlFetch:
        return self.kql._blocking(tuple(ids), int(from_ms) - int(from_ms) % BUCKET_MS, int(to_ms))

    def fetch(self, symbol_ids, from_ms: int, to_ms: int, timeout_s: Optional[float] = None) -> defer.Deferred:
        self.calls += 1
        req = self.qdb.request(symbol_ids, from_ms, to_ms)
        t = self.timeout_s if timeout_s is None else timeout_s
        d = defer.maybeDeferred(self._defer, auto_blocking, self.qdb.reader, self._kql_blocking, req,
                                self.freshness_ms, self.gap_max_ms, t)
        if self._reactor is not None and t and not d.called:
            d.addTimeout(t * (len(req.chunks()) + 4), self._reactor)
        return d
