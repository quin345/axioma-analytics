"""Batched, bounded, non-blocking QuestDB sink (ILP over HTTP).

put() only appends to an in-memory deque; a flusher task ships batches in a worker
thread every flush_interval_s (or once flush_rows are waiting), so the websocket read
loop never waits on I/O. If QuestDB is unreachable the batch stays queued and the
flush is retried with backoff; only beyond max_buffer_rows is the oldest data dropped
(and counted in the log).
"""
import asyncio
import math
import time
from collections import deque

import requests

from . import log
from .parse import Row
from .schema import TS_COLUMNS

_KEY_ESC = str.maketrans({" ": "\\ ", ",": "\\,", "=": "\\=", "\n": "\\n", "\r": "\\r", "\\": "\\\\"})
_STR_ESC = str.maketrans({'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r"})


def _field(name, v):
    """One ILP field 'name=value', or None if the value is null/non-finite."""
    if v is None:
        return None
    k = name.translate(_KEY_ESC)
    if isinstance(v, bool):
        return f"{k}={'t' if v else 'f'}"
    if isinstance(v, int):
        return f"{k}={v}t" if name in TS_COLUMNS else f"{k}={v}i"
    if isinstance(v, float):
        return f"{k}={v!r}" if math.isfinite(v) else None
    return f'{k}="{str(v).translate(_STR_ESC)}"'


def format_row(row):
    """Row -> one ILP line (precision=u, so the trailing timestamp is microseconds)."""
    head = row.table.translate(_KEY_ESC)
    for k, v in row.symbols.items():
        if v is not None:
            head += f",{k.translate(_KEY_ESC)}={str(v).translate(_KEY_ESC)}"
    fields = [f for f in (_field(k, v) for k, v in row.columns.items()) if f is not None]
    return f"{head} {','.join(fields)} {row.at_us}"


def format_rows(rows):
    return "".join(format_row(r) + "\n" for r in rows)


class Sink:
    def __init__(self, cfg, session=None):
        self.url = cfg.questdb_http + "/write?precision=u"
        self.flush_interval = cfg.flush_interval_s
        self.flush_rows = cfg.flush_rows
        self.max_rows = cfg.max_buffer_rows
        self.q = deque()
        self.dropped = 0
        self.written = 0
        self.skip_tables = frozenset(getattr(cfg, "qdb_skip_tables", ()))
        self.skipped = 0            # rows not written because their table is in QDB_SKIP_TABLES
        self.session = session or requests.Session()
        self._wake = asyncio.Event()
        self._stopping = False
        self._last_drop_log = 0.0

    def put(self, row):
        if row.table in self.skip_tables:
            self.skipped += 1
            return
        self.q.append(row)
        if len(self.q) > self.max_rows:
            n = len(self.q) - self.max_rows + self.max_rows // 10
            for _ in range(n):
                self.q.popleft()
            self.dropped += n
            now = time.monotonic()
            if now - self._last_drop_log > 5:
                self._last_drop_log = now
                log.error("sink buffer full, dropped oldest rows", dropped_now=n, dropped_total=self.dropped)
        if len(self.q) >= self.flush_rows:
            self._wake.set()

    def put_many(self, rows):
        for r in rows:
            self.put(r)

    def event(self, symbol, kind, detail="", at_us=None):
        """Collector event row; ts = local time (or at_us, so the bus copy carries the same ts)."""
        log.info("event", symbol=symbol, kind=kind, detail=detail)
        self.put(Row("bn_collector_event", {"symbol": symbol, "kind": kind},
                     {"detail": detail}, at_us if at_us is not None else time.time_ns() // 1000))

    def _post(self, body):
        r = self.session.post(self.url, data=body.encode(), timeout=10)
        return r.status_code, r.text[:300]

    async def _flush_once(self, max_batch=20000):
        batch = [self.q.popleft() for _ in range(min(len(self.q), max_batch))]
        if not batch:
            return True
        if any(a.at_us > b.at_us for a, b in zip(batch, batch[1:])):
            # one ILP request per table is one commit: time-ordered rows avoid an out-of-order merge
            batch.sort(key=lambda r: (r.table, r.at_us))     # stable within (table, ts)
        try:
            code, text = await asyncio.to_thread(self._post, format_rows(batch))
        except Exception as e:  # connection refused, timeout, ...
            self.q.extendleft(reversed(batch))
            log.warn("questdb write failed, will retry", err=repr(e), queued=len(self.q))
            return False
        if code in (200, 204):
            self.written += len(batch)
            return True
        if 400 <= code < 500:  # malformed data: retrying cannot help
            log.error("questdb rejected batch, dropped", status=code, body=text, rows=len(batch))
            self.dropped += len(batch)
            return True
        self.q.extendleft(reversed(batch))
        log.warn("questdb write error, will retry", status=code, body=text, queued=len(self.q))
        return False

    async def run(self):
        backoff = 0.0
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), self.flush_interval)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            if backoff:
                await asyncio.sleep(backoff)
            while self.q:
                if not await self._flush_once():
                    backoff = min(30.0, max(1.0, backoff * 2))
                    break
                backoff = 0.0
            else:
                backoff = 0.0
            if self._stopping and not self.q:
                return

    async def close(self, timeout=10.0):
        """Best-effort final flush."""
        end = time.monotonic() + timeout
        while self.q and time.monotonic() < end:
            if not await self._flush_once():
                await asyncio.sleep(0.5)
