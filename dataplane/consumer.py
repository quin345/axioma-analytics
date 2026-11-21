"""Pull-consumer base class for sinks (qdb-writer, fabric-shipper, es-forwarder).

At-least-once: a batch is acked only after `sink.write(envs)` returned. If the sink raises, the
batch is nak'ed (redelivered after a backoff) and nothing is acked, so a crash or a failure never
loses a message; it can only cause a redelivery.

Sink contract (idempotent):
  * `write(envs)` receives a list of decoded Envelopes in stream order and must be safe to call
    again with any of the same envelopes (a redelivery after a crash between write and ack, or
    JetStream's duplicate window letting one through). Use the natural keys: `rows.KEYS` for
    QuestDB DEDUP UPSERT KEYS, the Fabric PK (`rows.arrow.SPECS[t].pk`), `env.msg_id` for whole
    messages.
  * It must return only after the data is durable in the sink (QuestDB HTTP 2xx, Fabric commit,
    Event Hub send_batch returned) and raise on any failure, including partial ones.

Malformed or semantically invalid messages (envelope.validate) are not retried: they are copied
to `ops.reject.<stream>` with the reason and then acked.

Metrics (Consumer.metrics): fetched, processed, rejected, redelivered, sink_errors, gaps,
gap_msgs, late, dups, and gauges num_pending, num_ack_pending, ack_floor_age_s,
lag_ms_last (now - ts_pub of the newest message), recv_lag_ms_last (now - ts_recv).
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from .envelope import Envelope, EnvelopeError, now_us, validate
from .gaps import GapTracker
from .metrics import Metrics
from .pull import PullClient, ack_meta

log = logging.getLogger("dataplane.consumer")


class Sink:
    """Interface only; see the module docstring for the idempotency contract."""

    async def write(self, envs):
        raise NotImplementedError


class Consumer:
    def __init__(self, js, stream, durable, sink, *, nc=None, sub_factory=None, batch=500,
                 fetch_timeout=1.0, lag_interval=5.0, nak_delay=2.0, max_nak_delay=30.0, gaps=None,
                 metrics=None, validate_fn=validate, linger_s=0.0, max_batch_msgs=None):
        self.js = js
        self._nc = nc
        self._sub_factory = sub_factory
        self.stream = stream
        self.durable = durable
        self.sink = sink
        self.batch = batch
        self.fetch_timeout = fetch_timeout
        self.lag_interval = lag_interval
        self.nak_delay = nak_delay
        self.max_nak_delay = max_nak_delay
        self.gaps = gaps if gaps is not None else GapTracker()
        self.metrics = metrics or Metrics()
        self.validate_fn = validate_fn
        self._stop = asyncio.Event()
        self._sub = None
        self._fail = 0
        self._last_lag = 0.0
        # Linger batching: with linger_s > 0 the fetched messages are collected and handed to the sink
        # in one write once linger_s has passed since the first of them was fetched, or max_batch_msgs
        # are collected (keep it below the durable's max_ack_pending). They are acked only after that
        # write returned; on failure all of them are nak'ed. linger_s == 0: write and ack per fetch.
        self.linger_s = linger_s
        self.max_batch_msgs = max_batch_msgs or batch
        self._pend = []             # [(msg, env)] fetched, validated, not yet written
        self._pend_since = 0.0

    def stop(self):
        """Ask run() to finish: the batch in flight is completed and acked first."""
        self._stop.set()

    async def run(self):
        if self._sub_factory is not None:
            self._sub = await self._sub_factory()
        else:
            self._sub = await PullClient(self._nc or self.js._nc, self.stream, self.durable).start()
        try:
            while not self._stop.is_set():
                timeout = self.fetch_timeout
                if self._pend:
                    timeout = max(0.005, min(timeout, self._pend_since + self.linger_s - time.monotonic()))
                msgs = await self._fetch(timeout)
                if msgs:
                    await self._ingest(msgs)
                if self._pend and (len(self._pend) >= self.max_batch_msgs
                                   or time.monotonic() - self._pend_since >= self.linger_s):
                    await self._flush()
                await self._maybe_lag()
            await self._flush()         # stop(): write and ack what is collected
        finally:
            try:
                await self._sub.unsubscribe()
            except Exception:
                pass

    async def _fetch(self, timeout=None):
        from nats.errors import TimeoutError as NatsTimeout
        try:
            return await self._sub.fetch(self.batch, timeout=timeout or self.fetch_timeout)
        except (NatsTimeout, asyncio.TimeoutError):
            return []
        except Exception as e:      # connection loss, consumer deleted, ...
            self.metrics.inc("fetch_errors")
            log.warning("fetch failed: %r", e)
            await self._sleep(1.0)
            return []

    async def _sleep(self, s):
        try:
            await asyncio.wait_for(self._stop.wait(), s)
        except asyncio.TimeoutError:
            pass

    async def _handle(self, msgs):
        """Ingest one fetch and write it at once (no linger)."""
        await self._ingest(msgs)
        await self._flush()

    async def _ingest(self, msgs):
        """Validate and gap-track a fetch; the valid messages join the pending batch."""
        m = self.metrics
        m.inc("fetched", len(msgs))
        add = []
        for msg in msgs:
            try:
                env = Envelope.from_bytes(msg.data)
                self.validate_fn(env)
            except EnvelopeError as e:
                if not await self._reject(msg, e):
                    await self._nak_batch(msgs, [])
                    return
                continue
            env.delivered, env.stream_seq = ack_meta(msg)
            if env.delivered > 1:
                m.inc("redelivered")
            self._track(env)
            add.append((msg, env))
        if add and not self._pend:
            self._pend_since = time.monotonic()
        self._pend += add

    async def _flush(self):
        """Write the pending batch to the sink, then ack it (nak it all on failure)."""
        m = self.metrics
        pend, self._pend = self._pend, []
        ok = [msg for msg, _ in pend]
        envs = [env for _, env in pend]
        newest = envs[-1] if envs else None
        if envs:
            try:
                await self.sink.write(envs)
            except Exception as e:
                m.inc("sink_errors")
                self._fail += 1
                delay = min(self.max_nak_delay, self.nak_delay * 2 ** (self._fail - 1))
                log.warning("sink write failed for %d messages (%r), retry in %.1fs", len(envs), e, delay)
                await self._nak_batch([], ok, delay)
                await self._sleep(delay)
                return
            self._fail = 0
        await asyncio.gather(*(msg.ack() for msg in ok))
        m.inc("processed", len(ok))
        if newest is not None:
            now = now_us()
            m.set("lag_ms_last", round((now - newest.ts_pub) / 1000, 2))
            m.set("recv_lag_ms_last", round((now - newest.ts_recv) / 1000, 2))

    async def _nak_batch(self, extra, ok, delay=None):
        for msg in list(extra) + list(ok):
            try:
                await msg.nak(delay=delay or self.nak_delay)
            except Exception:
                pass

    def _track(self, env):
        status, lo, hi = self.gaps.observe(env.src, env.run, env.pseq)
        if status == "gap":
            self.metrics.inc("gaps")
            self.metrics.inc("gap_msgs", hi - lo + 1)
            log.warning("gap: src=%s run=%s pseq %d..%d missing (%d messages)",
                        env.src, env.run[:8], lo, hi, hi - lo + 1)
        elif status == "late":
            self.metrics.inc("late")
        elif status == "dup":
            self.metrics.inc("dups")

    async def _reject(self, msg, err):
        """Copy a bad message to ops.reject.<stream> and ack it. False if the copy failed."""
        try:
            await self.js.publish(f"ops.reject.{self.stream.lower()}", msg.data,
                                  headers={"Reject-Reason": str(err)[:200],
                                           "Reject-Subject": msg.subject})
        except Exception as e:
            log.warning("cannot publish reject (%r); will retry the batch", e)
            return False
        await msg.ack()
        self.metrics.inc("rejected")
        log.warning("rejected %s: %s", msg.subject, err)
        return True

    async def _maybe_lag(self):
        now = time.monotonic()
        if now - self._last_lag < self.lag_interval:
            return
        self._last_lag = now
        try:
            self.metrics_from_info(await self.js.consumer_info(self.stream, self.durable))
        except Exception as e:
            log.debug("consumer_info failed: %r", e)

    def metrics_from_info(self, info):
        m = self.metrics
        m.set("num_pending", info.num_pending)
        m.set("num_ack_pending", info.num_ack_pending)
        m.set("num_redelivered_server", info.num_redelivered)
        m.set("ack_floor_age_s", ack_floor_age(info))


def ack_floor_age(info, now=None):
    """Seconds since the ack floor last moved (None if the server does not report it)."""
    la = getattr(info.ack_floor, "last_active", None)
    if la is None:
        return None
    if isinstance(la, datetime):
        t = la if la.tzinfo else la.replace(tzinfo=timezone.utc)
        return round(((now or datetime.now(timezone.utc)) - t).total_seconds(), 1)
    return round((now or time.time()) - float(la), 1)
