"""Collector hardening tests. No network: the producer, reactor and cTrader client are faked."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collector"))

from config import Config, load_config  # noqa: E402
from ctrader_session import CTraderSession  # noqa: E402
from main import Collector  # noqa: E402
from order_book import OrderBook  # noqa: E402
from sink import EventHubSink  # noqa: E402

# The exact record the collector sent before the hardening change (field names are
# a contract with the KQL table dom_ctrader.agg_dom).
RECORD_KEYS = {
    "eventId", "timestamp", "eventSeq", "eventDate", "total_bid", "total_ask",
    "best_bid", "best_ask", "imbalance", "imbalance_ratio", "vwap_bid", "vwap_ask",
    "vwap_spread", "rel_spread", "rel_vwap_spread", "broker", "ctidTraderAccountId",
    "symbolId", "valid", "bids", "asks",
}


class FakeBatch:
    def __init__(self, key, limit):
        self.partition_key, self.events, self._limit = key, [], limit

    def add(self, event):
        if len(self.events) >= self._limit:
            raise ValueError("too large")
        self.events.append(event)


class FakeProducer:
    def __init__(self, limit=1000, fail=False):
        self.sent, self.closed, self._limit, self._fail = [], False, limit, fail

    def create_batch(self, partition_key=None):
        return FakeBatch(partition_key, self._limit)

    def send_batch(self, batch):
        if self._fail:
            raise ConnectionError("hub down")
        self.sent.append(batch)

    def close(self):
        self.closed = True


def cfg(**kw):
    base = dict(
        eventhub_namespace="ns", eventhub_name="hub", ctrader_client_id="i",
        ctrader_client_secret="s", access_token="t", ctid_trader_account_id=42,
        symbols=["XAUUSD"], broker="b", ctrader_host="demo", stall_seconds=300,
    )
    base.update(kw)
    return Config(**base)


def depth_event(symbol_id=7, bid=353362000, ask=353364000):
    def quote(qid, side, price):
        q = mock.MagicMock(id=qid, size=5)
        q.HasField.side_effect = lambda f: f == side
        setattr(q, side, price)
        return q
    return SimpleNamespace(
        symbolId=symbol_id, deletedQuotes=[],
        newQuotes=[quote(1, "bid", bid), quote(2, "ask", ask)],
    )


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_collector(producer=None, **cfg_kw):
    producer = producer or FakeProducer()
    sink = EventHubSink("ns", "hub", producer=producer)
    stops = []
    clock = Clock()
    c = Collector(cfg(**cfg_kw), sink, lambda: stops.append(1), clock)
    return c, producer, stops, clock


class SinkTests(unittest.TestCase):
    def test_partition_key_set(self):
        c, producer, _, _ = make_collector()
        c.on_spot(SimpleNamespace(timestamp=1700000000000), "XAUUSD")
        c.on_depth(depth_event(symbol_id=7), "XAUUSD")
        c.flush()
        self.assertEqual([b.partition_key for b in producer.sent], ["42-7"])
        self.assertEqual(len(producer.sent[0].events), 1)

    def test_full_buffer_flushes_without_timer(self):
        producer = FakeProducer()
        sink = EventHubSink("ns", "hub", producer=producer, max_buffered=2)
        sink.send({"a": 1}, "k")
        self.assertEqual(producer.sent, [])
        sink.send({"a": 2}, "k")
        self.assertEqual(len(producer.sent[0].events), 2)

    def test_oversize_batch_is_split_not_dropped(self):
        producer = FakeProducer(limit=2)
        sink = EventHubSink("ns", "hub", producer=producer)
        for i in range(5):
            sink.send({"i": i}, "k")
        sink.flush()
        self.assertEqual([len(b.events) for b in producer.sent], [2, 2, 1])

    def test_send_failure_raises_and_keeps_records(self):
        sink = EventHubSink("ns", "hub", producer=FakeProducer(fail=True))
        sink.send({"a": 1}, "k")
        with self.assertRaises(ConnectionError):
            sink.flush()
        self.assertEqual(sink._count, 1)


class SeqTests(unittest.TestCase):
    def test_seq_starts_above_previous_run_and_is_monotonic(self):
        previous_run = OrderBook("X")
        last_prev = [previous_run.apply(depth_event()) for _ in range(1000)][-1]
        restarted = OrderBook("X")
        seqs = [restarted.apply(depth_event()) for _ in range(5)]
        self.assertGreater(seqs[0], last_prev)
        self.assertEqual(seqs, sorted(set(seqs)))

    def test_event_id_format(self):
        c, producer, _, _ = make_collector()
        c.on_spot(SimpleNamespace(timestamp=1700000000000), "XAUUSD")
        c.on_depth(depth_event(symbol_id=7), "XAUUSD")
        c.flush()
        import json
        rec = json.loads(producer.sent[0].events[0].body_as_str())
        self.assertEqual(rec["eventId"], f"42-7-{rec['eventSeq']}")

    def test_record_field_set_and_raw_prices_unchanged(self):
        import json
        c, producer, _, _ = make_collector()
        c.on_spot(SimpleNamespace(timestamp=1700000000000), "XAUUSD")
        c.on_depth(depth_event(bid=353362000), "XAUUSD")
        c.flush()
        rec = json.loads(producer.sent[0].events[0].body_as_str())
        self.assertEqual(set(rec), RECORD_KEYS)
        self.assertEqual(rec["best_bid"], 353362000.0)
        self.assertEqual(rec["ctidTraderAccountId"], "42")
        self.assertEqual(rec["symbolId"], "7")


class FatalTests(unittest.TestCase):
    def test_fatal_sets_nonzero_exit_and_stops(self):
        c, producer, stops, _ = make_collector()
        c.fatal("boom")
        self.assertEqual(stops, [1])
        self.assertEqual(c.finish(), 1)
        self.assertTrue(producer.closed)

    def test_send_failure_in_flush_is_fatal_via_finish(self):
        c, _, _, _ = make_collector(producer=FakeProducer(fail=True))
        c.on_spot(SimpleNamespace(timestamp=1700000000000), "XAUUSD")
        c.on_depth(depth_event(), "XAUUSD")
        c.fatal("send failed")  # what main's timer errback does
        self.assertEqual(c.finish(), 1)

    def test_unflushable_events_at_shutdown_give_nonzero(self):
        c, _, _, _ = make_collector(producer=FakeProducer(fail=True))
        c.on_spot(SimpleNamespace(timestamp=1700000000000), "XAUUSD")
        c.on_depth(depth_event(), "XAUUSD")
        c.begin_shutdown()
        self.assertEqual(c.finish(), 1)

    def test_stall_is_fatal_only_while_spots_flow(self):
        c, _, stops, clock = make_collector(stall_seconds=60)
        c.on_spot(SimpleNamespace(timestamp=1), "XAUUSD")
        clock.now += 30
        c.on_spot(SimpleNamespace(timestamp=2), "XAUUSD")
        clock.now += 40   # 70s without depth, spot 40s ago
        c.check_stall()
        self.assertEqual(stops, [1])
        self.assertEqual(c.exit_code, 1)

    def test_no_stall_when_spots_also_silent_or_disabled(self):
        c, _, stops, clock = make_collector(stall_seconds=60)
        c.on_spot(SimpleNamespace(timestamp=1), "XAUUSD")
        clock.now += 500   # market closed: nothing at all
        c.check_stall()
        c2, _, stops2, clock2 = make_collector(stall_seconds=0)
        c2.on_spot(SimpleNamespace(timestamp=1), "XAUUSD")
        clock2.now += 5
        c2.on_spot(SimpleNamespace(timestamp=2), "XAUUSD")
        clock2.now += 500
        c2.check_stall()
        self.assertEqual(stops + stops2, [])

    def test_stall_seconds_config(self):
        env = dict(
            CTRADER_HOST="demo", symbols="X", eventhub_namespace="n", eventhub_endpoint="h",
            ctrader_client_id="i", ctrader_client_secret="s", access_token="t",
            ctidTraderAccountId="1", broker="b",
        )
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_config().stall_seconds, 300)
        with mock.patch.dict(os.environ, dict(env, stall_seconds="0"), clear=True):
            self.assertEqual(load_config().stall_seconds, 0)


class SessionFatalTests(unittest.TestCase):
    def make_session(self):
        fatals = []
        with mock.patch("ctrader_session.Client"):
            s = CTraderSession(cfg(), lambda *a: None, lambda *a: None, fatals.append)
        return s, fatals

    def test_disconnect_is_fatal(self):
        s, fatals = self.make_session()
        s._on_disconnected(None, "connection lost")
        self.assertEqual(len(fatals), 1)

    def test_error_response_is_fatal(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAErrorRes
        s, fatals = self.make_session()
        s._handle(ProtoOAErrorRes(errorCode="CH_ACCESS_TOKEN_INVALID", description="bad"))
        self.assertEqual(len(fatals), 1)
        self.assertIn("CH_ACCESS_TOKEN_INVALID", fatals[0])

    def test_unknown_symbol_is_fatal(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOASymbolsListRes
        s, fatals = self.make_session()
        res = ProtoOASymbolsListRes()
        res.symbol.add(symbolId=1, symbolName="EURUSD")
        with mock.patch("ctrader_session.Protobuf.extract", return_value=res):
            s._on_message(None, object())
        self.assertEqual(len(fatals), 1)
        self.assertIn("XAUUSD", fatals[0])

    def test_callback_exception_is_fatal(self):
        s, fatals = self.make_session()
        s._on_depth = mock.Mock(side_effect=ConnectionError("hub down"))
        s._symbol_names = {7: "XAUUSD"}
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOADepthEvent
        with mock.patch("ctrader_session.Protobuf.extract",
                        return_value=ProtoOADepthEvent(symbolId=7)):
            s._on_message(None, object())
        self.assertEqual(len(fatals), 1)


class SigtermTests(unittest.TestCase):
    def test_sigterm_flushes_pending_and_exits_zero(self):
        c, producer, _, _ = make_collector()
        c.on_spot(SimpleNamespace(timestamp=1700000000000), "XAUUSD")
        c.on_depth(depth_event(), "XAUUSD")
        self.assertEqual(producer.sent, [])     # still buffered
        c.begin_shutdown()                      # reactor's 'before shutdown' trigger
        c.fatal("Disconnected from cTrader: closed by shutdown")   # must be ignored
        self.assertEqual(c.finish(), 0)
        self.assertEqual(len(producer.sent), 1)
        self.assertTrue(producer.closed)


if __name__ == "__main__":
    unittest.main()
