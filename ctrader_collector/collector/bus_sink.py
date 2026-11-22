"""Publish the collector's events to the local NATS JetStream bus (axioma-analytics dataplane, phase P5).

The Twisted reactor thread must never wait for NATS. The bridge:

* one daemon thread runs its own asyncio loop, which owns two `dataplane.publisher.Publisher`s
  (depth and spot: each has its own run id and contiguous pseq, so the depth-only es-forwarder sees no
  pseq holes caused by spot messages);
* the reactor thread builds the adapters.Event (cheap, ~10 events/s) and appends it to a bounded
  hand-off deque (`deque.append` is atomic in CPython), then wakes the loop with
  `call_soon_threadsafe` only when no wake-up is already pending. Nothing on that path can block:
  no lock is held across I/O, the wake-up is a non-blocking self-pipe write;
* the loop thread moves hand-off items into the publishers in FIFO order (pseq = reactor order). From
  there the publisher's own bounded buffer, JetStream acks, Msg-Id dedup and retries apply;
* `flush()` (the 0.25 s LoopingCall) is a health check only: it raises if the loop thread died or the
  hand-off overflowed (the loop is stuck) and logs the publisher counters once a minute;
* `close()` runs after the reactor stopped: it drains the hand-off and the publishers (best effort,
  `close_timeout` s) and raises if messages are left, so a lossy exit is visible (exit code 1).

A NATS outage is not fatal: messages stay in the publisher buffer (bounded by BUS_BUFFER_MSGS /
BUS_BUFFER_MB; beyond it the oldest are dropped and show downstream as a (run, pseq) gap). Exiting would
lose the buffer and not fix NATS. `fatal_after_s` > 0 makes a disconnect longer than that fatal.
"""
import asyncio
import logging
import os
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone

log = logging.getLogger(__name__)

DEFAULT_DATAPLANE_ROOT = "/root/axioma-analytics"


def import_dataplane(root=None):
    """Make the axioma-analytics `dataplane` package importable (it lives in the other repo)."""
    root = root or os.environ.get("DATAPLANE_ROOT", DEFAULT_DATAPLANE_ROOT)
    if root and root not in sys.path:
        sys.path.append(root)
    from dataplane import adapters
    from dataplane.publisher import Publisher
    return adapters, Publisher


def iso_us(us):
    """Microseconds since the epoch -> ISO-8601 UTC with microseconds (same style as `timestamp`)."""
    return datetime.fromtimestamp(us // 1_000_000, tz=timezone.utc).replace(
        microsecond=us % 1_000_000).isoformat()


def _opt(event, name):
    """Optional protobuf field: None when absent (cTrader sends bid/ask only when they changed)."""
    try:
        return getattr(event, name) if event.HasField(name) else None
    except (AttributeError, ValueError):
        return getattr(event, name, None)


class BusSink:
    def __init__(self, src, *, url="nats://127.0.0.1:4222", max_buffer_msgs=100_000,
                 max_buffer_mb=48, handoff_max=20_000, fatal=False, fatal_after_s=0.0,
                 close_timeout=10.0, stats_every_s=60.0, publisher_cls=None, adapters=None,
                 clock=time.monotonic):
        if publisher_cls is None or adapters is None:
            ad, pub = import_dataplane()
            adapters = adapters or ad
            publisher_cls = publisher_cls or pub
        self.adapters = adapters
        self.src = src
        self._fatal = fatal
        self._fatal_after_s = fatal_after_s
        self._close_timeout = close_timeout
        self._stats_every_s = stats_every_s
        self._clock = clock
        self._handoff = deque()
        self._handoff_max = handoff_max
        self._wake_pending = False
        self.handoff_dropped = 0
        self._spot_seq = {}               # symbolId -> last seq (starts at wall-clock us, like eventSeq)
        self._down_since = None
        self._last_stats = clock()
        self._last_problem_log = None
        self._error = None
        self._started = threading.Event()
        self._loop = asyncio.new_event_loop()
        kw = dict(url=url, max_buffer_msgs=max_buffer_msgs, max_buffer_bytes=int(max_buffer_mb * 1024 * 1024))
        self._depth_pub = publisher_cls(src, **kw)
        self._spot_pub = publisher_cls(src + "/spot", **kw)
        self._thread = threading.Thread(target=self._thread_main, name="bus-sink", daemon=True)
        self._thread.start()
        if not self._started.wait(10) or self._error is not None:
            raise RuntimeError(f"bus sink thread did not start: {self._error!r}")

    # -- loop thread --------------------------------------------------------------------------
    def _thread_main(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._start())
            self._started.set()
            self._loop.run_forever()
        except BaseException as e:      # noqa: BLE001  (reported by flush())
            self._error = e
            log.exception("bus sink loop died")
        finally:
            self._started.set()

    async def _start(self):
        await self._depth_pub.start()
        await self._spot_pub.start()

    def _drain(self):
        """Loop thread: hand-off -> publishers, FIFO."""
        self._wake_pending = False
        q = self._handoff
        while q:
            kind, ev, recv_us = q.popleft()
            pub = self._depth_pub if kind == "depth" else self._spot_pub
            try:
                pub.publish_event(ev, recv_us)
            except (ValueError, KeyError, TypeError) as e:     # malformed event (e.g. NaN): never retried
                log.error("bus: cannot publish %s %s: %r", kind, ev.key, e)

    # -- reactor thread (never blocks) ----------------------------------------------------------
    def _put(self, kind, ev, recv_us):
        if len(self._handoff) >= self._handoff_max:
            self.handoff_dropped += 1
            if self.handoff_dropped == 1 or self.handoff_dropped % 1000 == 0:
                log.error("bus: hand-off full (loop thread stuck?), dropped %d", self.handoff_dropped)
            return
        self._handoff.append((kind, ev, recv_us))
        if not self._wake_pending:
            self._wake_pending = True
            try:
                self._loop.call_soon_threadsafe(self._drain)
            except RuntimeError:            # loop closed: flush() reports it
                self._wake_pending = False

    def send(self, record, partition_key=None, *, timestamp_ms=None, recv_us):
        """One agg_dom record (the Event Hub body) as ctrader.depth. The partition key is implied by
        the subject (md.ctrader.depth.<broker>.<account>.<symbolId>)."""
        self._put("depth", self.adapters.ctrader_depth(record, timestamp_ms), recv_us)

    def send_spot(self, broker, account, event, recv_us):
        """One ProtoOASpotEvent as ctrader.spot (skipped without a timestamp: ts_exch is required)."""
        ts = _opt(event, "timestamp")
        if not ts:
            return
        sid = event.symbolId
        seq = self._spot_seq.get(sid)
        seq = (time.time_ns() // 1000 if seq is None else seq) + 1
        self._spot_seq[sid] = seq
        bid, ask = _opt(event, "bid"), _opt(event, "ask")
        self._put("spot", self.adapters.ctrader_spot(broker, account, sid, seq, ts, bid, ask), recv_us)

    def flush(self):
        """Health check (no I/O). Raises only if fatal (SINK=bus); otherwise logs, rate-limited."""
        problem = None
        now = self._clock()
        if self._error is not None or not self._thread.is_alive():
            problem = "bus sink loop thread is dead: %r" % (self._error,)
        elif self.handoff_dropped:
            problem = "bus hand-off overflowed (%d events dropped)" % self.handoff_dropped
        else:
            if self._depth_pub.connected:
                self._down_since = None
            elif self._down_since is None:
                self._down_since = now
            elif self._fatal_after_s and now - self._down_since > self._fatal_after_s:
                problem = "bus unreachable for %.0fs" % (now - self._down_since)
        if now - self._last_stats >= self._stats_every_s:
            self._last_stats = now
            log.info("bus stats %s", self.stats())
        if problem:
            if self._fatal:
                raise RuntimeError(problem)
            if self._last_problem_log is None or now - self._last_problem_log > 30:
                self._last_problem_log = now
                log.error("bus problem (not fatal with SINK=both): %s", problem)

    def stats(self):
        out = dict(handoff=len(self._handoff), handoff_dropped=self.handoff_dropped,
                   connected=self._depth_pub.connected)
        for name, pub in (("depth", self._depth_pub), ("spot", self._spot_pub)):
            snap = pub.metrics.snapshot()
            for k in ("published", "acked", "dup_acks", "retried", "dropped", "rejected", "buffered"):
                out[name + "_" + k] = snap.get(k, 0)
        return out

    def close(self):
        """After the reactor stopped: drain everything (best effort). Raises if messages are left."""
        if self._error is not None or not self._thread.is_alive():
            raise RuntimeError("bus sink loop thread is dead: %r" % (self._error,))

        async def _close():
            self._drain()
            left = await asyncio.gather(self._depth_pub.close(self._close_timeout),
                                        self._spot_pub.close(self._close_timeout))
            return sum(left)

        fut = asyncio.run_coroutine_threadsafe(_close(), self._loop)
        try:
            left = fut.result(self._close_timeout + 5)
        finally:
            log.info("bus stopped %s", self.stats())
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(5)
        if left or self.handoff_dropped:
            raise RuntimeError("bus: %d messages unsent at exit, %d dropped" % (left, self.handoff_dropped))
