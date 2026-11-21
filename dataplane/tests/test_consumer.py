"""Consumer base class with fake pull subscription / messages."""
import asyncio
import time
from types import SimpleNamespace

from nats.errors import TimeoutError as NatsTimeout

from ..consumer import Consumer, Sink, ack_floor_age
from . import golden_cases as g


class FakeMsg:
    def __init__(self, data, seq, delivered=1, subject="md.binance.agg_trade.X"):
        self.data, self.subject = data, subject
        self.delivered, self.seq = delivered, seq
        self.acked = self.naked = False
        self.nak_delay = None

    @property
    def reply(self):
        return f"$JS.ACK.S.d.{self.delivered}.{self.seq}.{self.seq}.1700000000000000000.0"

    async def ack(self):
        self.acked = True

    async def nak(self, delay=None):
        self.naked, self.nak_delay = True, delay


class FakeSub:
    def __init__(self, batches, on_empty):
        self.batches, self.on_empty = list(batches), on_empty

    async def fetch(self, n, timeout=None):
        if self.batches:
            return self.batches.pop(0)
        self.on_empty()
        raise NatsTimeout()

    async def unsubscribe(self):
        pass

    async def consumer_info(self):
        return SimpleNamespace(num_pending=7, num_ack_pending=3, num_redelivered=1,
                               ack_floor=SimpleNamespace(last_active=None))


class FakeJS:
    def __init__(self, batches):
        self.batches, self.published, self.fail_publish = batches, [], False
        self.sub = None

    async def sub_factory(self):
        self.sub = FakeSub(self.batches, self.cons.stop)
        return self.sub

    async def consumer_info(self, stream, durable):
        return SimpleNamespace(num_pending=7, num_ack_pending=3, num_redelivered=1,
                               ack_floor=SimpleNamespace(last_active=None))

    async def publish(self, subject, data, headers=None):
        if self.fail_publish:
            raise RuntimeError("nats down")
        self.published.append((subject, data, headers))


class ListSink(Sink):
    def __init__(self, fail_times=0):
        self.batches, self.fail_times = [], fail_times

    async def write(self, envs):
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("sink down")
        self.batches.append(list(envs))


def msgs(pseqs, name="binance.agg_trade"):
    return [FakeMsg(g.envelope(name, pseq=p).to_bytes(), seq=100 + p) for p in pseqs]


def run(batches, sink, **kw):
    js = FakeJS(batches)
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=js.sub_factory, nak_delay=0.01,
                 fetch_timeout=0.01, validate_fn=lambda e: e, **kw)
    js.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    return c, js


def test_ack_only_after_sink_confirmed():
    b = msgs([1, 2, 3])
    sink = ListSink()
    seen_acked = []

    orig = sink.write

    async def write(envs):
        seen_acked.append([m.acked for m in b])       # nothing may be acked while the sink writes
        await orig(envs)
    sink.write = write
    c, _ = run([b], sink)
    assert seen_acked == [[False, False, False]] and all(m.acked for m in b)
    assert [e.pseq for e in sink.batches[0]] == [1, 2, 3]
    assert (sink.batches[0][0].stream_seq, sink.batches[0][0].delivered) == (101, 1)
    assert c.metrics.get("processed") == 3 and c.metrics.get("lag_ms_last") is not None


def test_sink_failure_naks_and_acks_nothing_then_redelivery_succeeds():
    first = msgs([1, 2])
    again = msgs([1, 2])
    for m in again:
        m.delivered = 2
    sink = ListSink(fail_times=1)
    c, _ = run([first, again], sink)
    assert all(m.naked and not m.acked for m in first)
    assert all(m.acked for m in again) and c.metrics.get("sink_errors") == 1
    assert c.metrics.get("redelivered") == 2


def test_gap_detection_and_metrics():
    c, _ = run([msgs([1, 2]), msgs([5, 6]), msgs([3])], ListSink())
    assert c.metrics.get("gaps") == 1 and c.metrics.get("gap_msgs") == 2 and c.metrics.get("late") == 1
    assert c.gaps.missing() == [("binance-collector@XAUUSDT", g.RUN, 4, 4)]


def test_invalid_message_goes_to_ops_reject_and_is_acked():
    bad = FakeMsg(b"not json", 1)
    good = msgs([1])
    sink = ListSink()
    c, js = run([[bad] + good], sink)
    assert bad.acked and c.metrics.get("rejected") == 1
    assert js.published[0][0] == "ops.reject.md_binance" and js.published[0][1] == b"not json"
    assert "Reject-Reason" in js.published[0][2] and len(sink.batches[0]) == 1


def test_reject_publish_failure_naks_the_batch():
    bad = FakeMsg(b"{}", 1)
    js = FakeJS([[bad], []])
    js.fail_publish = True
    c = Consumer(js, "MD_BINANCE", "qdb_writer", ListSink(), sub_factory=js.sub_factory, nak_delay=0.01,
                 fetch_timeout=0.01)
    js.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert bad.naked and not bad.acked


def test_graceful_stop_finishes_the_batch_in_flight():
    b = msgs([1, 2, 3])
    sink = ListSink()
    js = FakeJS([b])
    c = Consumer(js, "S", "d", sink, sub_factory=js.sub_factory, fetch_timeout=0.01, validate_fn=lambda e: e)
    js.cons = c
    orig = sink.write

    async def write(envs):
        c.stop()                      # stop requested while the batch is being written
        await orig(envs)
    sink.write = write
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert all(m.acked for m in b)


def test_ack_meta_parses_v1_and_v2_reply_subjects():
    from ..pull import ack_meta
    v1 = SimpleNamespace(reply="$JS.ACK.MD.qdb.3.1234.77.1700000000000000000.5")
    v2 = SimpleNamespace(reply="$JS.ACK.dom.hash.MD.qdb.2.99.7.1700000000000000000.0.tok")
    assert ack_meta(v1) == (3, 1234) and ack_meta(v2) == (2, 99)


def test_lag_metrics_from_consumer_info():
    c = Consumer(None, "S", "d", ListSink())
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    info = SimpleNamespace(num_pending=11, num_ack_pending=2, num_redelivered=0,
                           ack_floor=SimpleNamespace(last_active=now - timedelta(seconds=42)))
    c.metrics_from_info(info)
    assert c.metrics.get("num_pending") == 11 and 41 <= c.metrics.get("ack_floor_age_s") <= 44
    assert ack_floor_age(SimpleNamespace(ack_floor=SimpleNamespace(last_active=None))) is None


# -- linger batching -------------------------------------------------------------------------------------
class LingerSub:
    """Hands out the scripted fetches at once, then times out like an idle stream (honouring the timeout)."""

    def __init__(self, batches):
        self.batches, self.timeouts = list(batches), []

    async def fetch(self, n, timeout=None):
        self.timeouts.append(timeout)
        if self.batches:
            return self.batches.pop(0)
        await asyncio.sleep(timeout)
        raise NatsTimeout()

    async def unsubscribe(self):
        pass


def run_linger(batches, sink, **kw):
    js = FakeJS([])
    sub = LingerSub(batches)

    async def factory():
        return sub
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=factory, nak_delay=0.01, max_nak_delay=0.01,
                 fetch_timeout=0.02, validate_fn=lambda e: e, **kw)
    sink.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    return c, sub


class StopSink(ListSink):
    """Records when and with what ack state each write happened, then stops the consumer."""

    def __init__(self, stop_after=1, **kw):
        super().__init__(**kw)
        self.stop_after, self.log = stop_after, []

    async def write(self, envs):
        self.log.append((time.monotonic(), len(envs)))
        await super().write(envs)
        if len(self.batches) >= self.stop_after:
            self.cons.stop()


def test_linger_collects_fetches_into_one_write_after_linger_and_acks_after_it():
    a, b = msgs([1, 2]), msgs([3, 4])
    sink = StopSink()
    acked_at_write = []
    orig = sink.write

    async def write(envs):
        acked_at_write.append([m.acked for m in a + b])
        await orig(envs)
    sink.write = write
    t0 = time.monotonic()
    c, sub = run_linger([a, b], sink, linger_s=0.15)
    assert [[e.pseq for e in x] for x in sink.batches] == [[1, 2, 3, 4]]       # one write for both fetches
    assert sink.log[0][0] - t0 >= 0.14                                           # ... only after the linger
    assert acked_at_write == [[False] * 4] and all(m.acked for m in a + b)
    assert max(sub.timeouts[2:]) <= 0.02 and c.metrics.get("processed") == 4


def test_linger_flushes_early_at_the_message_cap():
    batches = [msgs([1, 2]), msgs([3, 4]), msgs([5, 6])]
    sink = StopSink(stop_after=1)
    t0 = time.monotonic()
    run_linger(batches, sink, linger_s=30.0, max_batch_msgs=3)
    assert [[e.pseq for e in x] for x in sink.batches] == [[1, 2, 3, 4]]
    assert time.monotonic() - t0 < 5                                            # not the 30 s linger
    assert all(m.acked for m in batches[0] + batches[1])


def test_linger_failure_acks_nothing_and_naks_every_collected_message():
    a, b = msgs([1, 2]), msgs([3])
    sink = StopSink(fail_times=1)

    async def write(envs):
        sink.cons.stop()
        raise RuntimeError("sink down")
    sink.write = write
    run_linger([a, b], sink, linger_s=0.05, max_batch_msgs=3)
    assert all(m.naked and not m.acked for m in a + b)


def test_stop_flushes_what_is_collected():
    a = msgs([1, 2])
    sink = ListSink()
    js = FakeJS([a])
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=js.sub_factory, nak_delay=0.01,
                 fetch_timeout=0.01, validate_fn=lambda e: e, linger_s=60.0)
    js.cons = c                                                                   # stops at the first empty fetch
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert [e.pseq for e in sink.batches[0]] == [1, 2] and all(m.acked for m in a)


def test_linger_gap_detection_still_runs_per_message():
    sink = StopSink()
    c, _ = run_linger([msgs([1, 2]), msgs([5, 6])], sink, linger_s=0.1)
    assert c.metrics.get("gaps") == 1 and c.metrics.get("gap_msgs") == 2
