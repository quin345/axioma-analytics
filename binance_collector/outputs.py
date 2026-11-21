"""Where the collector's data goes: QuestDB directly (today), the bus, or both.

SINK=questdb  the QuestDB sink only (default; no dependency on NATS or the dataplane package)
SINK=both     QuestDB directly AND the bus: the 48 h parallel run of phase P3
SINK=bus      the bus only; a qdb-writer (dataplane/qdb_writer.py) writes QuestDB

Everything here is called from the websocket read loop, so nothing awaits: the QuestDB sink only
appends to a deque, the bus publisher only appends to its bounded buffer. A failure on the bus side
is counted and logged and never reaches the QuestDB path or the read loop.
"""
import asyncio
import time

from . import log
from .parse import snapshot_rows


class BusSink:
    """Publishes the collector's messages as envelopes (dataplane, envelope v1).

    Two publishers share `src` but have their own run id and pseq: market data goes to MD_BINANCE,
    collector events to OPS. A (src, run) sequence is therefore contiguous inside one stream, so a
    consumer of one stream sees a real gap, never the other stream's messages as holes.
    """

    def __init__(self, cfg, publisher_cls=None):
        if publisher_cls is None:
            from dataplane.publisher import Publisher     # lazy: SINK=questdb must not need nats
            publisher_cls = Publisher
        src = "binance-collector@" + ",".join(cfg.symbols)
        self.md = publisher_cls(src, cfg.nats_url, max_buffer_msgs=cfg.bus_buffer_msgs,
                                max_buffer_bytes=cfg.bus_buffer_mb * 1024 * 1024,
                                inflight_batches=getattr(cfg, "bus_inflight_batches", None))
        self.ops = publisher_cls(src, cfg.nats_url, max_buffer_msgs=20_000,
                                 max_buffer_bytes=16 * 1024 * 1024)
        self.errors = 0
        self._last_err_log = 0.0
        from dataplane import adapters
        self._ad = adapters

    async def start(self):
        await self.md.start()
        await self.ops.start()

    def _fail(self, what, exc):
        self.errors += 1
        now = time.monotonic()
        if now - self._last_err_log > 10:
            self._last_err_log = now
            log.error("bus publish failed", what=what, err=repr(exc), errors=self.errors)

    def market(self, raw, recv_ns):
        try:
            recv_us = recv_ns // 1000
            for ev in self._ad.binance_from_ws(raw, recv_ns):
                self.md.publish_event(ev, recv_us)
        except Exception as e:
            self._fail("market", e)

    def l5(self, row):
        try:
            self.md.publish_event(self._ad.binance_book_l5(row), row.columns["recv_ts"])
        except Exception as e:
            self._fail("book_l5", e)

    def snapshot(self, symbol, snap, recv_us):
        try:
            self.md.publish_event(self._ad.binance_snapshot(symbol, snap, recv_us), recv_us)
        except Exception as e:
            self._fail("snapshot", e)

    def event(self, symbol, kind, detail, at_us):
        try:
            self.ops.publish_event(self._ad.binance_collector_event(symbol, kind, detail, at_us), at_us)
        except Exception as e:
            self._fail("event", e)

    def stats(self):
        out = {f"md_{k}": v for k, v in self.md.metrics.snapshot().items()}
        out.update({f"ops_{k}": v for k, v in self.ops.metrics.snapshot().items()})
        out["bus_errors"] = self.errors
        return out

    async def close(self, timeout=10.0):
        """Best-effort drain; returns the number of messages left unsent."""
        left = await self.md.close(timeout)
        left += await self.ops.close(3.0)
        return left


class Outputs:
    """Fan-out used by Collector. `qdb` is a sink.Sink or None, `bus` a BusSink or None."""

    def __init__(self, qdb=None, bus=None):
        assert qdb is not None or bus is not None
        self.qdb, self.bus = qdb, bus

    def market(self, raw, recv_ns, rows):
        """One parsed websocket message: its bn_* rows (book_ticker, agg_trade, mark_price)."""
        if self.qdb:
            self.qdb.put_many(rows)
        if self.bus:
            self.bus.market(raw, recv_ns)

    def l5(self, row):
        """A bn_book_l5 row derived from the synced book (only emitted when the top 5 changed)."""
        if self.qdb:
            self.qdb.put(row)
        if self.bus:
            self.bus.l5(row)

    def l5_many(self, rows):
        for r in rows:
            self.l5(r)

    def snapshot(self, symbol, snap, recv_us):
        if self.qdb:
            self.qdb.put_many(snapshot_rows(symbol, snap, recv_us))
        if self.bus:
            self.bus.snapshot(symbol, snap, recv_us)     # the adapter keeps the top 5 levels

    def event(self, symbol, kind, detail=""):
        at_us = time.time_ns() // 1000     # one timestamp for both copies (they must compare equal)
        if self.qdb:
            self.qdb.event(symbol, kind, detail, at_us)
        else:
            log.info("event", symbol=symbol, kind=kind, detail=detail)
        if self.bus:
            self.bus.event(symbol, kind, detail, at_us)

    def stats(self):
        out = {}
        if self.qdb:
            out.update(qdb_written=self.qdb.written, qdb_dropped=self.qdb.dropped, qdb_queued=len(self.qdb.q),
                       qdb_skipped=self.qdb.skipped)
        if self.bus:
            out.update(self.bus.stats())
        return out

    async def stats_loop(self, interval=60.0):
        while True:
            await asyncio.sleep(interval)
            log.info("sink stats", **self.stats())
