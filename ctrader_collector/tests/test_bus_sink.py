"""BusSink (P5): the Twisted to asyncio bridge, the SINK modes eventhub / both / bus, D5 ts_recv, D6 spot.

Needs the axioma-analytics dataplane package: DATAPLANE_ROOT (default /root/axioma-analytics) must point
at a checkout that has it. No network: NATS is the dataplane tests' FakeNC, Event Hub a fake producer.
"""
import json
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collector"))
sys.path.insert(0, os.path.dirname(__file__))

import bus_sink  # noqa: E402
from config import load_config  # noqa: E402
from main import Collector, make_sinks  # noqa: E402
from sink import EventHubSink  # noqa: E402

adapters, Publisher = bus_sink.import_dataplane()
from dataplane import es_forwarder  # noqa: E402
from dataplane.envelope import Envelope  # noqa: E402
from dataplane.publisher import AckTracker, _Conn  # noqa: E402
from dataplane.tests.test_publisher import FakeNC  # noqa: E402

from test_collector import RECORD_KEYS, FakeProducer, cfg, depth_event  # noqa: E402

SPOT_TS = 1700000000000


class Pubs:
    """publisher_cls for BusSink: real dataplane Publishers, each on its own fake NATS."""

    def __init__(self, mode="ok"):
        self.ncs, self.pubs, self.mode = [], [], mode

    def __call__(self, src, **kw):
        nc = FakeNC()
        nc.mode = self.mode
        self.ncs.append(nc)

        async def connector():
            acks = AckTracker(nc)
            await acks.start()
            return _Conn(nc, acks)
        p = Publisher(src, connector=connector, ack_timeout=0.2, **kw)
        self.pubs.append(p)
        return p

    def stored(self, i):
        return [Envelope.from_bytes(self.ncs[i].stored[m]) for m in self.ncs[i].order]


def make_bus(pubs=None, **kw):
    pubs = pubs or Pubs()
    kw.setdefault("close_timeout", 2.0)
    return bus_sink.BusSink("ctrader-collector@b-42-XAUUSD", publisher_cls=pubs, adapters=adapters, **kw), pubs


def spot(ts=SPOT_TS, bid=None, ask=None, symbol_id=7):
    return SimpleNamespace(timestamp=ts, bid=bid, ask=ask, symbolId=symbol_id)


def run_collector(sink_mode, fixed_ns=1_700_000_000_123_456_000):
    """Feed one spot + 3 depth events; returns (collector, producer, pubs)."""
    producer = FakeProducer() if sink_mode != "bus" else None
    eh = EventHubSink("ns", "hub", producer=producer) if producer else None
    bus, pubs = make_bus() if sink_mode != "eventhub" else (None, None)
    c = Collector(cfg(sink=sink_mode), eh, lambda: None, bus=bus, bus_strict=sink_mode == "bus",
                  wall_us=lambda: 1_700_000_000_500_000)
    with mock.patch("order_book.time.time_ns", return_value=fixed_ns):
        c.on_spot(spot(bid=353362000, ask=353364000), "XAUUSD")
        for i in range(3):
            c.on_depth(depth_event(bid=353362000 + i), "XAUUSD")
    c.flush()
    return c, producer, pubs


def bodies(producer):
    return [e.body_as_str() for b in producer.sent for e in b.events]


class BothModeTests(unittest.TestCase):
    def test_event_hub_body_is_unchanged_except_the_appended_ts_recv(self):
        c0, p0, _ = run_collector("eventhub")
        c1, p1, pubs = run_collector("both")
        self.assertEqual(c0.finish(), 0)
        self.assertEqual(c1.finish(), 0)
        old, new = bodies(p0), bodies(p1)
        self.assertEqual(len(old), 3)
        self.assertEqual([b.partition_key for b in p0.sent], [b.partition_key for b in p1.sent])
        for o, n in zip(old, new):
            self.assertEqual(set(json.loads(o)), RECORD_KEYS)             # eventhub mode: exactly as before
            self.assertEqual(set(json.loads(n)), RECORD_KEYS | set(["ts_recv"]))
            appended = n[len(o) - 1:]
            self.assertEqual(n[:len(o) - 1], o[:-1])                      # the old bytes, unchanged
            self.assertEqual(appended, ', "ts_recv": "2023-11-14T22:13:20.500000+00:00"' + chr(125))

    def test_bus_payload_is_the_event_hub_body_byte_for_byte(self):
        c, producer, pubs = run_collector("both")
        self.assertEqual(c.finish(), 0)                                   # close() drains the bus
        depth = pubs.stored(0)
        self.assertEqual([e.type for e in depth], ["ctrader.depth"] * 3)
        self.assertEqual([e.pseq for e in depth], [1, 2, 3])
        for env, b in zip(depth, bodies(producer)):
            self.assertEqual(es_forwarder.body(env), b)
            self.assertEqual(es_forwarder.partition_key(env), "42-7")
            self.assertEqual(env.subject, "md.ctrader.depth.b.42.7")
            self.assertEqual((env.ts_recv, env.ts_exch, env.ts_exch_src),
                             (1_700_000_000_500_000, SPOT_TS * 1000, "last_spot"))
            self.assertEqual(env.src, "ctrader-collector@b-42-XAUUSD")
            self.assertEqual(env.key, json.loads(b)["eventId"])

    def test_spot_ticks_are_published_on_their_own_sequence(self):
        c, _, pubs = run_collector("both")
        c.finish()
        (s,) = pubs.stored(1)
        self.assertEqual((s.type, s.src, s.pseq, s.ts_exch),
                         ("ctrader.spot", "ctrader-collector@b-42-XAUUSD/spot", 1, SPOT_TS * 1000))
        self.assertEqual(s.payload["bid"], 353362000.0)
        self.assertEqual(s.subject, "md.ctrader.spot.b.42.7")
        self.assertGreater(s.payload["seq"], 1_600_000_000_000_000)   # starts at wall-clock us like eventSeq

    def test_a_bus_error_never_touches_the_event_hub_path(self):
        producer = FakeProducer()
        bus = mock.Mock()
        bus.send.side_effect = RuntimeError("bus broken")
        bus.send_spot.side_effect = RuntimeError("bus broken")
        bus.close.side_effect = RuntimeError("left 5")
        c = Collector(cfg(sink="both"), EventHubSink("ns", "hub", producer=producer), lambda: None, bus=bus,
                      bus_strict=False)
        c.on_spot(spot(), "XAUUSD")
        c.on_depth(depth_event(), "XAUUSD")
        c.flush()
        self.assertEqual(len(bodies(producer)), 1)
        self.assertEqual(c.bus_errors, 2)
        self.assertEqual(c.finish(), 0)                # a lossy bus close is logged, not fatal, with SINK=both


class BusModeTests(unittest.TestCase):
    def test_bus_only_sends_nothing_to_event_hub_and_exits_zero(self):
        c, producer, pubs = run_collector("bus")
        self.assertIsNone(producer)
        self.assertEqual(c.finish(), 0)
        self.assertEqual(len(pubs.stored(0)), 3)

    def test_bus_errors_are_fatal_with_sink_bus(self):
        bus = mock.Mock()
        bus.send.side_effect = RuntimeError("bus broken")
        c = Collector(cfg(sink="bus"), None, lambda: None, bus=bus, bus_strict=True)
        c.on_spot(spot(), "XAUUSD")
        with self.assertRaises(RuntimeError):         # the session turns this into fatal(), exit 1
            c.on_depth(depth_event(), "XAUUSD")

    def test_unsent_messages_at_exit_make_the_exit_code_one(self):
        pubs = Pubs(mode="down")
        bus, _ = make_bus(pubs, close_timeout=0.3, fatal=True)
        c = Collector(cfg(sink="bus"), None, lambda: None, bus=bus, bus_strict=True)
        c.on_spot(spot(), "XAUUSD")
        c.on_depth(depth_event(), "XAUUSD")
        self.assertEqual(c.finish(), 1)


class BlockingPublisher:
    """A publisher whose publish_event blocks the loop thread until released (a stuck loop)."""

    def __init__(self, src, **kw):
        self.release = threading.Event()
        self.got = []
        self.connected = False
        self.metrics = SimpleNamespace(snapshot=lambda: dict())

    async def start(self):
        pass

    def publish_event(self, ev, recv_us):
        self.release.wait(5)
        self.got.append(ev.key)

    async def close(self, timeout):
        return 0


class BridgeTests(unittest.TestCase):
    def row(self, i):
        return dict(eventId="42-7-%d" % i, timestamp="2023-11-14T22:13:20+00:00", eventSeq=i, bids=[(1, 2)],
                    asks=[(3, 4)], ctidTraderAccountId="42", symbolId="7", broker="b")

    def test_a_stuck_loop_never_blocks_the_caller_and_the_hand_off_is_bounded(self):
        pubs = []

        def factory(src, **kw):
            pubs.append(BlockingPublisher(src))
            return pubs[-1]
        for fatal in (True, False):
            bus = bus_sink.BusSink("s", publisher_cls=factory, adapters=adapters, handoff_max=10, fatal=fatal)
            t0 = time.monotonic()
            for i in range(200):
                bus.send(self.row(i), timestamp_ms=SPOT_TS, recv_us=1)
            self.assertLess(time.monotonic() - t0, 0.5)          # 200 sends while the loop is stuck
            self.assertGreater(bus.handoff_dropped, 150)
            if fatal:
                with self.assertRaises(RuntimeError):
                    bus.flush()
            else:
                bus.flush()                                       # logged only
            for p in pubs[-2:]:
                p.release.set()
            with self.assertRaises(RuntimeError):                 # drops are reported at exit
                bus.close()

    def test_nats_down_buffers_and_is_not_fatal_unless_configured(self):
        clock = [0.0]
        bus, pubs = make_bus(Pubs(mode="down"), fatal=True, clock=lambda: clock[0], close_timeout=0.2)
        for i in range(20):
            bus.send(self.row(i), timestamp_ms=SPOT_TS, recv_us=1)
        time.sleep(0.2)
        clock[0] = 10_000.0
        bus.flush()                                               # disconnected for long: still fine
        self.assertEqual(bus.stats()["depth_published"], 20)
        self.assertEqual(pubs.ncs[0].stored, dict())
        pubs.ncs[0].mode = "ok"                                    # NATS back: everything arrives, in order
        deadline = time.monotonic() + 5
        while len(pubs.ncs[0].stored) < 20 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([e.pseq for e in pubs.stored(0)], list(range(1, 21)))
        bus.close()

    def test_fatal_after_a_long_disconnect_when_configured(self):
        clock = [0.0]
        bus, pubs = make_bus(Pubs(), fatal=True, fatal_after_s=60, clock=lambda: clock[0], close_timeout=0.2)
        pubs.ncs[0].is_connected = False
        bus.flush()                                               # first seen down at t=0
        clock[0] = 59.0
        bus.flush()
        clock[0] = 61.0
        with self.assertRaises(RuntimeError):
            bus.flush()
        pubs.ncs[0].is_connected = True

    def test_spot_without_timestamp_is_skipped_and_absent_sides_are_null(self):
        bus, pubs = make_bus()
        bus.send_spot("b", 42, spot(ts=0), recv_us=1)
        bus.send_spot("b", 42, spot(bid=5), recv_us=1)
        bus.send_spot("b", 42, spot(ask=6), recv_us=2)
        bus.close()
        s = pubs.stored(1)
        self.assertEqual([(e.payload["bid"], e.payload["ask"]) for e in s], [(5.0, None), (None, 6.0)])
        self.assertEqual(s[1].payload["seq"], s[0].payload["seq"] + 1)

    def test_protobuf_optional_fields(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOASpotEvent
        ev = ProtoOASpotEvent(ctidTraderAccountId=42, symbolId=7, bid=353362000, timestamp=SPOT_TS)
        self.assertEqual(bus_sink._opt(ev, "bid"), 353362000)
        self.assertIsNone(bus_sink._opt(ev, "ask"))
        self.assertEqual(bus_sink._opt(ev, "timestamp"), SPOT_TS)

    def test_iso_us(self):
        self.assertEqual(bus_sink.iso_us(1_700_000_000_000_001), "2023-11-14T22:13:20.000001+00:00")


class ReactorTests(unittest.TestCase):
    def test_real_twisted_reactor_keeps_ticking_while_nats_is_unreachable(self):
        """The production shape: the Twisted reactor drives the Collector, NATS never answers (connect hangs),
        and a 5 ms LoopingCall must keep its rhythm while 500 depth events are published; no single
        bus call takes longer than a few ms (a blocking send would wait for the 30 s connect)."""
        from twisted.internet import reactor
        from twisted.internet.task import LoopingCall

        class Hanging(Pubs):
            def __call__(self, src, **kw):
                async def connector():
                    import asyncio
                    await asyncio.sleep(30)          # a NATS that never completes the handshake
                p = Publisher(src, connector=connector, **kw)
                self.pubs.append(p)
                return p
        bus, _ = make_bus(Hanging(), fatal=True, close_timeout=0.1)
        c = Collector(cfg(sink="bus"), None, reactor.stop, bus=bus, bus_strict=True)
        ticks = []
        n = [0]
        send_s = []
        real_send = bus.send

        def timed_send(*a, **k):
            t = time.monotonic()
            real_send(*a, **k)
            send_s.append(time.monotonic() - t)
        bus.send = timed_send

        def tick():
            ticks.append(time.monotonic())

        def feed():
            c.on_spot(spot(), "XAUUSD")
            for _ in range(10):
                c.on_depth(depth_event(), "XAUUSD")
                n[0] += 1
            c.flush()
            if n[0] < 500:
                reactor.callLater(0.005, feed)

        LoopingCall(tick).start(0.005)
        reactor.callLater(0.01, feed)
        reactor.callLater(1.5, reactor.stop)
        reactor.run(installSignalHandlers=False)
        gaps = [b - a for a, b in zip(ticks, ticks[1:])]
        self.assertEqual(n[0], 500)
        self.assertEqual(len(send_s), 500)
        self.assertLess(max(send_s), 0.02)
        self.assertGreater(len(ticks), 50)
        self.assertLess(max(gaps), 0.1)            # never blocked (a blocking send would stall for >= 30 s)
        self.assertEqual(bus.stats()["depth_buffered"], 500)
        self.assertEqual(c.finish(), 1)            # nothing could be sent: a lossy exit is exit 1


class ConfigTests(unittest.TestCase):
    ENV = dict(CTRADER_HOST="demo", symbols="XAUUSD", eventhub_namespace="n", eventhub_endpoint="h",
               ctrader_client_id="i", ctrader_client_secret="s", access_token="t", ctidTraderAccountId="42",
               broker="b")

    def load(self, **kw):
        env = dict(self.ENV)
        env.update(kw)
        with mock.patch.dict(os.environ, env, clear=True):
            return load_config()

    def test_default_is_eventhub_and_imports_no_bus(self):
        c = self.load()
        self.assertEqual((c.sink, c.uses_eventhub, c.uses_bus), ("eventhub", True, False))
        with mock.patch("sink.EventHubProducerClient"), mock.patch("sink.DefaultAzureCredential"):
            eh, bus = make_sinks(c)
        self.assertIsNotNone(eh)
        self.assertIsNone(bus)
        self.assertEqual(c.instance, "b-42-XAUUSD")

    def test_sink_values_and_bus_settings(self):
        c = self.load(SINK="Both", BUS_BUFFER_MSGS="5000", BUS_BUFFER_MB="8", BUS_FATAL_SECONDS="120",
                      NATS_URL="nats://127.0.0.1:4333")
        self.assertEqual((c.sink, c.bus_buffer_msgs, c.bus_buffer_mb, c.bus_fatal_seconds, c.nats_url),
                         ("both", 5000, 8, 120, "nats://127.0.0.1:4333"))
        with self.assertRaises(RuntimeError):
            self.load(SINK="kafka")
        with self.assertRaises(RuntimeError):
            self.load(BUS_BUFFER_MSGS="0")

    def test_bus_mode_does_not_need_event_hub_settings(self):
        env = dict(self.ENV, SINK="bus")
        env.pop("eventhub_namespace")
        env.pop("eventhub_endpoint")
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().sink, "bus")
        env["SINK"] = "both"
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                load_config()

    def test_make_sinks_builds_both_with_the_instance_as_src(self):
        c = self.load(SINK="both")
        created = []

        class FakeBus:
            def __init__(self, src, **kw):
                created.append((src, kw))
        with mock.patch("sink.EventHubProducerClient"), mock.patch("sink.DefaultAzureCredential"), \
                mock.patch("bus_sink.BusSink", FakeBus):
            eh, bus = make_sinks(c)
        self.assertIsNotNone(eh)
        self.assertEqual(created[0][0], "ctrader-collector@b-42-XAUUSD")
        self.assertEqual((created[0][1]["fatal"], created[0][1]["max_buffer_msgs"]), (False, 100_000))


if __name__ == "__main__":
    unittest.main()
