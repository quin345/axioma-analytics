"""Lean JetStream pull client (batch fetch on a durable consumer).

nats-py's `PullSubscription.fetch` costs about 60 us per message (a wait_for and callbacks per
message), which caps a Python consumer near 5 k msg/s. This client keeps ONE pull request
outstanding and takes messages from a callback-filled deque, so a fetch is one list slice.

* `fetch(batch, timeout)` returns whatever is queued (at least one message), never waits for a
  full batch, so latency stays low at low rates; raises asyncio.TimeoutError when nothing arrives.
* The next pull request is sent right after a fetch drains the queue, so the server fills the next
  batch while the caller processes the current one.
* A request that never answers is re-sent: at once after a reconnect (the server drops pull
  requests when it restarts), else after `expires + 2 s`; server status messages (404/408/409) end a request.
* Messages are plain nats-py `Msg` objects: ack with `await msg.ack()` / `msg.nak(delay=)`.
"""
import asyncio
import logging
import time
from collections import deque

import orjson

log = logging.getLogger("dataplane.pull")


class PullClient:
    def __init__(self, nc, stream, durable, *, expires=5.0):
        self.nc = nc
        self.subject = f"$JS.API.CONSUMER.MSG.NEXT.{stream}.{durable}"
        self.expires = expires
        self.q = deque()
        self.outstanding = 0        # messages requested and not yet delivered
        self.sent_at = 0.0
        self.requests = 0
        self._reconnects = 0
        self.statuses = {}
        self._ev = asyncio.Event()
        self._inbox = None
        self._sub = None

    async def start(self):
        self._inbox = self.nc.new_inbox()
        self._sub = await self.nc.subscribe(self._inbox, cb=self._on_msg)
        return self

    async def _on_msg(self, msg):
        h = msg.headers
        if h and "Status" in h:
            code = h["Status"]
            self.statuses[code] = self.statuses.get(code, 0) + 1
            if code in ("404", "408", "409", "503"):      # the request ended / cannot be served
                self.outstanding = 0
                if code in ("409", "503"):
                    log.warning("pull status %s %s", code, h.get("Description", ""))
            self._ev.set()
            return
        self.q.append(msg)
        if self.outstanding:
            self.outstanding -= 1
        self._ev.set()

    async def _request(self, batch):
        self.requests += 1
        self.outstanding = batch
        self.sent_at = time.monotonic()
        self._reconnects = self.nc.stats.get("reconnects", 0)
        await self.nc.publish(self.subject, orjson.dumps({"batch": batch, "expires": int(self.expires * 1e9)}),
                              reply=self._inbox)

    async def fetch(self, batch, timeout=1.0):
        end = time.monotonic() + timeout
        while not self.q:
            now = time.monotonic()
            if self.outstanding and (now - self.sent_at > self.expires + 2
                                     or self.nc.stats.get("reconnects", 0) != self._reconnects):
                self.outstanding = 0                     # lost request (server restart, reconnect)
            if not self.outstanding:
                if not self.nc.is_connected:
                    await asyncio.sleep(0.1)
                else:
                    await self._request(batch)
            left = end - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError()
            self._ev.clear()
            if self.q:
                break
            try:
                await asyncio.wait_for(self._ev.wait(), left)
            except asyncio.TimeoutError:
                if not self.q:
                    raise
        out = []
        n = min(batch, len(self.q))
        for _ in range(n):
            out.append(self.q.popleft())
        if not self.outstanding and self.nc.is_connected:
            await self._request(batch)                    # keep the server filling the next batch
        return out

    async def unsubscribe(self):
        if self._sub is not None:
            await self._sub.unsubscribe()


def ack_meta(msg):
    """(delivery count, stream sequence) from the ack reply subject, without nats-py's
    Metadata object (which costs ~20 us per message).

    v1: $JS.ACK.<stream>.<consumer>.<delivered>.<sseq>.<cseq>.<ts>.<pending>
    v2: $JS.ACK.<domain>.<account hash>.<stream>.<consumer>.<delivered>.<sseq>.<cseq>.<ts>.<pending>.<token>
    """
    t = msg.reply.split(".")
    if len(t) == 9:
        return int(t[4]), int(t[5])
    return int(t[6]), int(t[7])
