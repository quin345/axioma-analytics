"""Async JetStream publisher for collectors.

`publish()` is synchronous and O(1): it stamps the envelope (run, pseq, ts_pub), encodes it
and appends it to a bounded in-memory buffer. It never awaits the network, so a websocket
read loop calling it is never blocked, whatever NATS is doing. A background task drains the
buffer in batches with JetStream publish acks:

* every message is published with `Nats-Msg-Id = "<type>:<key>"`; a retry after a lost ack
  hits the server's duplicate window and is acknowledged as `duplicate` (counted, not an error);
* up to `inflight_batches` batches are in flight at once (default 4): their messages are put on the
  wire strictly in order by the single drain task, only the waiting for the acks overlaps. After any
  failure no new batch starts; the in-flight ones finish and all failed messages go back to the
  front of the buffer in pseq order, so a retry can arrive after later messages (a gap that fills
  in as `late`) but never reorders anything that was acked;
* when NATS is down, unreachable or slow the messages stay buffered and are retried with
  backoff, in order, with the same bytes;
* only beyond `max_buffer_msgs` / `max_buffer_bytes` the OLDEST messages are dropped. pseq is
  assigned before buffering, so every drop shows up downstream as a (run, pseq) gap, and in the
  `dropped` counters here.

Not thread-safe: call from the event loop thread (see README for the Twisted bridge design).
"""
import asyncio
import logging
import os
import time
import uuid
from collections import deque

import orjson

from . import ENVELOPE_VERSION
from .envelope import MSG_ID_HEADER, Envelope, now_us
from .metrics import Metrics
from .types import TYPES

log = logging.getLogger("dataplane.publisher")

DEFAULT_URL = "nats://127.0.0.1:4222"


class SendBuffer:
    """Bounded FIFO of encoded messages. Drops the oldest beyond the bounds, with counters."""

    def __init__(self, max_msgs=1_000_000, max_bytes=768 * 1024 * 1024):
        self.max_msgs = max_msgs
        self.max_bytes = max_bytes
        self.q = deque()
        self.bytes = 0
        self.dropped = 0
        self.dropped_bytes = 0

    def __len__(self):
        return len(self.q)

    def push(self, item):
        """item = [subject, msg_id, data, pseq, attempts]. Returns the number of messages dropped."""
        self.q.append(item)
        self.bytes += len(item[2])
        dropped = 0
        while len(self.q) > self.max_msgs or self.bytes > self.max_bytes:
            old = self.q.popleft()
            self.bytes -= len(old[2])
            self.dropped_bytes += len(old[2])
            dropped += 1
        self.dropped += dropped
        return dropped

    def take(self, n):
        out = []
        while self.q and len(out) < n:
            it = self.q.popleft()
            self.bytes -= len(it[2])
            out.append(it)
        return out

    def requeue(self, items):
        """Put failed items back at the front, original order (no drop check: the next push does it)."""
        for it in reversed(items):
            self.q.appendleft(it)
            self.bytes += len(it[2])


class Publisher:
    def __init__(self, src, url=DEFAULT_URL, run=None, *, max_buffer_msgs=1_000_000,
                 max_buffer_bytes=768 * 1024 * 1024, batch=1000, ack_timeout=5.0,
                 metrics=None, connector=None, inflight_batches=None):
        self.src = src
        self.url = url
        self.run = run or uuid.uuid4().hex
        self.batch = batch
        self.ack_timeout = ack_timeout
        self.inflight_batches = max(1, inflight_batches if inflight_batches is not None
                                    else int(os.environ.get("BUS_INFLIGHT_BATCHES", 4)))
        self.metrics = metrics or Metrics()
        self.buffer = SendBuffer(max_buffer_msgs, max_buffer_bytes)
        self._connector = connector or self._connect
        self._pseq = 0
        self._wake = asyncio.Event()
        self._task = None
        self._closing = False
        self._conn = None          # object with .js, .is_connected, .close()
        self._last_drop_log = 0.0
        self._disc = asyncio.Event()   # set while the nats connection is down
        self._inflight = 0         # messages taken from the buffer and awaiting acks
        self._pending = deque()    # [(ack task, batch)] in flight, oldest first
        self._failed = False       # an in-flight batch had failures: start nothing new until drained

    # -- producer API (sync, non-blocking) -------------------------------------
    def publish(self, type_, key, payload, *, ts_exch, ts_event=None, ts_recv, ts_exch_src=None,
                subject=None):
        """Enqueue one message; returns its pseq. Raises ValueError/KeyError only for malformed
        input (unknown type, NaN in the payload) before anything is buffered."""
        spec = TYPES[type_]
        self._pseq += 1
        env = Envelope(type=type_, sv=1, key=key, src=self.src, run=self.run, pseq=self._pseq,
                       ts_exch=ts_exch, ts_event=ts_event, ts_recv=ts_recv, ts_pub=now_us(),
                       payload=payload, ts_exch_src=ts_exch_src, v=ENVELOPE_VERSION)
        data = env.to_bytes()
        subj = subject or env.subject
        dropped = self.buffer.push([subj, env.msg_id, data, self._pseq, 0])
        self.metrics.inc("published")
        if dropped:
            self.metrics.inc("dropped", dropped)
            self._log_drop(dropped)
        self.metrics.set("buffered", len(self.buffer))
        self._wake.set()
        return self._pseq

    def publish_event(self, ev, recv_us):
        """Publish an adapters.Event with the given receive time (us)."""
        return self.publish(ev.type, ev.key, ev.payload, ts_exch=ev.ts_exch, ts_event=ev.ts_event,
                            ts_recv=recv_us, ts_exch_src=ev.ts_exch_src)

    def _log_drop(self, n):
        now = time.monotonic()
        if now - self._last_drop_log > 5:
            self._last_drop_log = now
            log.error("send buffer full, dropped oldest messages (pseq gap): now=%d total=%d",
                      n, self.buffer.dropped)

    @property
    def buffered(self):
        return len(self.buffer)

    @property
    def connected(self):
        return self._conn is not None and self._conn.is_connected

    # -- lifecycle ---------------------------------------------------------------
    async def start(self):
        """Start the background drain task. Never raises: a down NATS only delays publishing."""
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=f"publisher-{self.src}")

    async def flush(self, timeout=10.0):
        """Wait until the buffer is empty and acked. Returns True if it drained in time."""
        end = time.monotonic() + timeout
        while (self.buffer or self._inflight) and time.monotonic() < end:
            self._wake.set()
            await asyncio.sleep(0.02)
        return not self.buffer and not self._inflight

    async def close(self, timeout=10.0):
        """Best-effort drain, then stop. Returns the number of messages left unsent."""
        await self.flush(timeout)
        self._closing = True
        self._wake.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, 2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
        if self._conn is not None:
            try:
                await asyncio.wait_for(self._conn.close(), 2.0)
            except Exception:
                pass
        return len(self.buffer)

    # -- connection ----------------------------------------------------------------
    async def _connect(self):
        import nats

        async def on_err(e):
            self.metrics.inc("nats_errors")
            log.warning("nats error: %r", e)

        async def on_disc():
            self._disc.set()
            self.metrics.inc("disconnects")
            log.warning("nats disconnected, buffering")

        async def on_reco():
            self._disc.clear()
            self.metrics.inc("reconnects")
            log.info("nats reconnected")

        nc = await nats.connect(self.url, name=self.src, connect_timeout=2, allow_reconnect=True,
                                max_reconnect_attempts=-1, reconnect_time_wait=0.5,
                                error_cb=on_err, disconnected_cb=on_disc, reconnected_cb=on_reco)
        acks = AckTracker(nc)
        await acks.start()
        return _Conn(nc, acks)

    # -- drain loop ------------------------------------------------------------------
    async def _run(self):
        backoff = 0.5
        send_backoff = 0.1
        try:
            while True:
                if self._closing and not self.buffer and not self._pending:
                    return
                if self._conn is None:
                    try:
                        self._conn = await self._connector()
                        backoff = 0.5
                    except Exception as e:
                        self.metrics.inc("connect_errors")
                        log.warning("cannot connect to NATS (%r), %d buffered", e, len(self.buffer))
                        await asyncio.sleep(backoff)
                        backoff = min(backoff * 2, 5.0)
                        continue
                if self._reap():
                    send_backoff = 0.1          # batches finished, none failed
                if self._failed:
                    # let the other in-flight batches settle, then retry everything that failed, in order
                    if self._pending:
                        await asyncio.wait([t for t, _ in self._pending])
                        self._reap()
                    self._failed = False
                    await asyncio.sleep(send_backoff)
                    send_backoff = min(send_backoff * 2, 1.0)
                    continue
                if not self._conn.is_connected:
                    await asyncio.sleep(0.2)
                    continue
                if not self.buffer or len(self._pending) >= self.inflight_batches:
                    # idle, or the window is full: wait for an ack wait to finish (or a new message)
                    self._wake.clear()
                    waits = [asyncio.ensure_future(self._wake.wait())] if len(self._pending) < self.inflight_batches \
                        else []
                    waits += [t for t, _ in self._pending]
                    if waits:
                        _d, pend = await asyncio.wait(waits, timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
                        for w in pend:
                            if w not in [t for t, _ in self._pending]:
                                w.cancel()
                    else:
                        await asyncio.sleep(0.5)
                    continue
                batch = self.buffer.take(self.batch)
                self._inflight += len(batch)
                self.metrics.set("buffered", len(self.buffer))
                self.metrics.set("inflight_batches", len(self._pending) + 1)
                # publish strictly in order here (the only place that touches the wire); only the ack
                # wait runs concurrently
                t0 = time.monotonic()
                st, publish_err = await self._publish(batch)
                task = asyncio.ensure_future(self._collect(batch, st, publish_err, t0))
                self._pending.append((task, batch))
        finally:
            for t, _ in self._pending:
                t.cancel()

    def _reap(self):
        """Finish the in-flight batches whose ack wait is over: failed items go back to the buffer
        front in pseq order, with the in-flight count updated in the same step (flush() relies on it)."""
        failed, finished = [], 0
        for ent in [e for e in self._pending if e[0].done()]:
            self._pending.remove(ent)
            self._inflight -= len(ent[1])
            finished += 1
            try:
                failed += ent[0].result()
            except Exception as e:      # _collect only fails if cancelled or on a bug
                log.error("ack wait failed unexpectedly (%r), requeueing the batch", e)
                failed += ent[1]
        if failed:
            failed.sort(key=lambda it: it[3])
            self.buffer.requeue(failed)
            self._failed = True
            self.metrics.set("buffered", len(self.buffer))
        return bool(finished) and not failed

    async def _publish(self, batch):
        """Put a batch on the wire in order. -> (ack state, publish error or None)."""
        conn = self._conn
        st = conn.acks.new_batch(len(batch))
        publish_err = None
        sent = 0
        try:
            for i, item in enumerate(batch):
                tok = conn.acks.register(st, i)
                try:
                    await conn.nc.publish(item[0], item[2], reply=conn.acks.prefix + tok,
                                          headers={MSG_ID_HEADER: item[1]})
                except Exception as e:
                    conn.acks.forget(tok)
                    if not _is_permanent(e):
                        raise
                    st.resolve(i, ("perm", repr(e)))     # e.g. larger than max_payload: never retry
                sent += 1
                if sent % 100 == 0:
                    await asyncio.sleep(0)               # let the websocket read loop run
        except Exception as e:      # connection closed mid-batch, outbound buffer full, ...
            publish_err = e
        # items never handed to the client have no pending ack: count them as resolved-failed
        for i in range(sent, len(batch)):
            st.resolve(i, ("err", "not sent"))
        return st, publish_err

    async def _collect(self, batch, st, publish_err, t0):
        """Await the acks of a published batch. Returns the items to retry."""
        conn = self._conn
        if st.left:
            # wait for the acks, but give up at once if the connection drops: those acks will never
            # come, and the retry is safe (same Msg-Id, absorbed by the duplicate window)
            waiters = [asyncio.ensure_future(st.done.wait()), asyncio.ensure_future(self._disc.wait())]
            try:
                _done, pending = await asyncio.wait(waiters, timeout=self.ack_timeout,
                                                    return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waiters:
                    w.cancel()
        conn.acks.drop(st)
        failed = []
        for item, res in zip(batch, st.results):
            kind = res[0] if res else "timeout"
            if kind == "ok":
                self.metrics.inc("acked")
                if res[1]:
                    self.metrics.inc("dup_acks")
            elif kind == "perm":
                self.metrics.inc("rejected")
                log.error("message rejected, dropped: %s subject=%s id=%s", res[1], item[0], item[1])
            else:
                failed.append(item)
                if kind == "api":
                    self.metrics.inc("ack_errors")
                    item[4] += 1
                    if item[4] >= MAX_API_ERRORS:     # a message the server keeps refusing must not block the queue
                        failed.pop()
                        self.metrics.inc("rejected")
                        log.error("message refused %d times, dropped: %s subject=%s id=%s",
                                  item[4], res[1], item[0], item[1])
        self.metrics.set("ack_ms_last", round((time.monotonic() - t0) * 1000, 2))
        if failed:
            self._failed = True         # stop the drain loop from starting new batches at once
            self.metrics.inc("retried", len(failed))
            log.warning("publish failed for %d/%d messages (%r), will retry; buffered=%d",
                        len(failed), len(batch), publish_err or "no/failed ack", len(self.buffer))
        return failed


MAX_API_ERRORS = 20


class _Batch:
    __slots__ = ("results", "left", "done", "tokens")

    def __init__(self, n):
        self.results = [None] * n
        self.left = n
        self.done = asyncio.Event()
        self.tokens = []

    def resolve(self, i, res):
        if self.results[i] is None:
            self.results[i] = res
            self.left -= 1
            if self.left <= 0:
                self.done.set()


class AckTracker:
    """One wildcard inbox subscription that receives every JetStream publish ack (no future per
    message): the reply subject carries a token that maps back to (batch, index)."""

    def __init__(self, nc):
        self.nc = nc
        self.prefix = None
        self.pending = {}
        self._n = 0

    async def start(self):
        self.prefix = self.nc.new_inbox() + "."
        await self.nc.subscribe(self.prefix + "*", cb=self._on_ack)

    def new_batch(self, n):
        return _Batch(n)

    def register(self, st, i):
        self._n += 1
        tok = str(self._n)
        self.pending[tok] = (st, i)
        st.tokens.append(tok)
        return tok

    def forget(self, tok):
        self.pending.pop(tok, None)

    def drop(self, st):
        for tok in st.tokens:
            self.pending.pop(tok, None)

    async def _on_ack(self, msg):
        ent = self.pending.pop(msg.subject[len(self.prefix):], None)
        if ent is None:
            return                              # ack of a batch that already timed out
        st, i = ent
        if msg.headers and "Status" in msg.headers:     # 503: no stream matches the subject
            st.resolve(i, ("err", msg.headers["Status"]))
            return
        try:
            d = orjson.loads(msg.data)
        except ValueError:
            st.resolve(i, ("err", "bad ack"))
            return
        if "error" in d:
            st.resolve(i, ("api", str(d["error"])[:200]))
        else:
            st.resolve(i, ("ok", bool(d.get("duplicate"))))


class _Conn:
    def __init__(self, nc, acks):
        self.nc, self.acks = nc, acks

    @property
    def is_connected(self):
        return self.nc.is_connected

    async def close(self):
        await self.nc.close()


def _is_permanent(exc):
    try:
        from nats.errors import MaxPayloadError
    except ImportError:     # pragma: no cover
        return False
    return isinstance(exc, MaxPayloadError)
