"""Publisher buffer / backpressure logic, with a fake JetStream (no network)."""
import asyncio
import json

from nats.errors import MaxPayloadError

from ..envelope import Envelope
from ..gaps import GapTracker
from ..publisher import AckTracker, Publisher, SendBuffer, _Conn
from . import golden_cases as g


def item(n, size=10):
    return [f"s.{n}", f"id:{n}", b"x" * size, n, 0]


def test_buffer_drops_oldest_beyond_msg_bound():
    b = SendBuffer(max_msgs=3)
    drops = [b.push(item(i)) for i in range(5)]
    assert drops == [0, 0, 0, 1, 1] and b.dropped == 2
    assert [it[3] for it in b.take(10)] == [2, 3, 4]       # newest kept, in order


def test_buffer_drops_oldest_beyond_byte_bound():
    b = SendBuffer(max_msgs=100, max_bytes=25)
    for i in range(4):
        b.push(item(i, 10))
    assert len(b) == 2 and b.bytes == 20 and b.dropped == 2 and b.dropped_bytes == 20


def test_take_and_requeue_keep_order_and_byte_count():
    b = SendBuffer()
    for i in range(5):
        b.push(item(i))
    first = b.take(3)
    b.requeue(first[1:])
    assert [it[3] for it in b.q] == [1, 2, 3, 4] and b.bytes == 40


class FakeAck:
    def __init__(self, subject, data, headers=None):
        self.subject, self.data, self.headers = subject, data, headers


class FakeNC:
    """Stands in for the nats connection AND the JetStream server: publish() stores the message
    (with Msg-Id dedup) and delivers an ack to the wildcard inbox callback, or misbehaves."""

    def __init__(self):
        self.stored = {}          # msg_id -> data (server-side dedup like JetStream)
        self.order = []
        self.mode = "ok"          # ok | down | lose_acks | api_error
        self.fail_id = None
        self.is_connected = True
        self.cb = None
        self.sent = 0

    def new_inbox(self):
        return "_INBOX.fake"

    async def subscribe(self, subject, cb=None):
        self.cb = cb

    async def publish(self, subject, payload=b"", reply="", headers=None):
        msg_id = headers["Nats-Msg-Id"]
        self.sent += 1
        if self.mode == "down":
            raise ConnectionError("closed")
        if msg_id == self.fail_id:
            raise MaxPayloadError()
        if self.mode == "api_error":
            self._ack(reply, b'{"error":{"code":503,"err_code":10077,"description":"too many"}}')
            return
        dup = msg_id in self.stored
        if not dup:
            self.stored[msg_id] = payload
            self.order.append(msg_id)
        if self.mode != "lose_acks":
            body = {"stream": "S", "seq": len(self.order)}
            if dup:
                body["duplicate"] = True
            self._ack(reply, json.dumps(body).encode())

    def _ack(self, reply, data):
        msg = FakeAck(reply, data)
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(self.cb(msg)))

    async def close(self):
        pass


def make(nc, **kw):
    async def connector():
        acks = AckTracker(nc)
        await acks.start()
        return _Conn(nc, acks)
    kw.setdefault("batch", 50)
    return Publisher("test@1", run="run1", connector=connector, ack_timeout=0.2, **kw)


def pub_n(p, n, start=1):
    for i in range(start, start + n):
        p.publish("binance.agg_trade", f"X:{i}", {"symbol": "X", "agg_id": i}, ts_exch=1_700_000_000_000_000,
                  ts_event=1_700_000_000_000_000, ts_recv=1_700_000_000_000_001)


def test_publish_is_synchronous_and_never_awaits_the_network():
    async def go():
        nc = FakeNC()
        p = make(nc)               # not started: nothing drains
        pub_n(p, 1000)
        assert p.buffered == 1000 and nc.stored == {} and p.metrics.get("published") == 1000
        ps = [Envelope.from_bytes(it[2]).pseq for it in p.buffer.q]
        assert ps == list(range(1, 1001))
    asyncio.run(go())


def test_drains_in_order_with_acks_and_envelope_fields():
    async def go():
        nc = FakeNC()
        p = make(nc)
        await p.start()
        pub_n(p, 120)
        assert await p.flush(5)
        assert p.metrics.get("acked") == 120 and nc.order == [f"binance.agg_trade:X:{i}" for i in range(1, 121)]
        e = Envelope.from_bytes(nc.stored["binance.agg_trade:X:7"])
        assert (e.src, e.run, e.pseq, e.type, e.v) == ("test@1", "run1", 7, "binance.agg_trade", 1)
        assert e.ts_pub >= e.ts_recv
        assert await p.close(1) == 0
    asyncio.run(go())


def test_outage_buffers_then_retries_in_order_without_loss():
    async def go():
        nc = FakeNC()
        nc.mode = "down"
        p = make(nc)
        await p.start()
        pub_n(p, 200)
        await asyncio.sleep(0.4)
        assert p.buffered == 200 and nc.stored == {} and p.metrics.get("retried") > 0
        pub_n(p, 50, 201)          # still accepted, still non-blocking
        nc.mode = "ok"
        assert await p.flush(10)
        assert list(nc.order) == [f"binance.agg_trade:X:{i}" for i in range(1, 251)]
        assert p.metrics.get("dropped") == 0
        await p.close(1)
    asyncio.run(go())


def test_lost_acks_are_retried_and_absorbed_by_msg_id_dedup():
    async def go():
        nc = FakeNC()
        nc.mode = "lose_acks"      # server stores, client never sees the ack
        p = make(nc)
        await p.start()
        pub_n(p, 30)
        await asyncio.sleep(0.5)
        nc.mode = "ok"
        assert await p.flush(10)
        assert len(nc.stored) == 30                         # stored once each
        assert p.metrics.get("dup_acks") == 30              # the retry hit the duplicate window
        await p.close(1)
    asyncio.run(go())


def test_overflow_drops_oldest_and_shows_as_pseq_gap():
    async def go():
        nc = FakeNC()
        nc.mode = "down"
        p = make(nc, max_buffer_msgs=100)
        await p.start()
        pub_n(p, 250)
        assert p.buffered == 100 and p.metrics.get("dropped") == 150 and p.buffer.dropped == 150
        nc.mode = "ok"
        assert await p.flush(10)
        # a consumer that had already seen pseq 1 sees the drop as a (run, pseq) gap
        t = GapTracker()
        t.observe("test@1", "run1", 1)
        for data in nc.stored.values():
            e = Envelope.from_bytes(data)
            t.observe(e.src, e.run, e.pseq)
        assert t.missing() == [("test@1", "run1", 2, 150)]
        await p.close(1)
    asyncio.run(go())


def test_permanent_error_is_dropped_not_retried_forever():
    async def go():
        nc = FakeNC()
        nc.fail_id = "binance.agg_trade:X:3"
        p = make(nc)
        await p.start()
        pub_n(p, 5)
        assert await p.flush(5)
        assert p.metrics.get("rejected") == 1 and p.metrics.get("acked") == 4 and len(nc.stored) == 4
        await p.close(1)
    asyncio.run(go())


def test_start_never_raises_when_nats_is_unreachable():
    async def go():
        async def connector():
            raise OSError("connection refused")
        p = Publisher("test@1", connector=connector)
        await p.start()
        pub_n(p, 10)
        await asyncio.sleep(0.2)
        assert p.buffered == 10 and p.metrics.get("connect_errors") >= 1 and not p.connected
        assert await p.close(0.1) == 10
    asyncio.run(go())


def test_publish_event_uses_adapter_events():
    async def go():
        p = make(FakeNC())
        pseq = p.publish_event(g.events()["ctrader.depth"][0], g.RECV_US)
        d = json.loads(p.buffer.q[0][2])
        assert pseq == 1 and d["ts_exch_src"] == "last_spot" and p.buffer.q[0][0] == "md.ctrader.depth.acgmarkets.49208255.136"
    asyncio.run(go())


def test_api_error_acks_are_retried_then_dropped_after_max_attempts():
    async def go():
        nc = FakeNC()
        nc.mode = "api_error"
        p = make(nc, batch=5)
        await p.start()
        pub_n(p, 3)
        await asyncio.sleep(0.3)
        assert p.metrics.get("ack_errors") >= 3
        from .. import publisher
        deadline = asyncio.get_running_loop().time() + 20
        while p.metrics.get("rejected") < 3 and asyncio.get_running_loop().time() < deadline:
            for it in list(p.buffer.q):
                it[4] = max(it[4], publisher.MAX_API_ERRORS - 1)   # next refusal is the last
            await asyncio.sleep(0.05)
        assert p.metrics.get("rejected") == 3 and p.buffered == 0
        await p.close(0.1)
    asyncio.run(go())
