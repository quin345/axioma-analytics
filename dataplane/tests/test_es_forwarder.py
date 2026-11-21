"""es-forwarder: byte-identical Event Hub bodies, partition keys, ack only after Event Hub confirmed, cutover skip."""
import asyncio
import json

import pytest

from .. import adapters
from .. import es_forwarder as f
from ..consumer import Consumer
from ..envelope import Envelope
from . import golden_cases as g
from .test_consumer import FakeJS, FakeMsg
from .test_ct_writer import RAW_ROW


def depth_env(i=0, account="48664595", sid="41", pseq=None, ts_recv=True):
    row = dict(RAW_ROW, eventSeq=5021 + i, eventId="%s-%s-%d" % (account, sid, 5021 + i),
               ctidTraderAccountId=account, symbolId=sid)
    if ts_recv:
        row["ts_recv"] = "2026-11-20T10:00:01.500000+00:00"
    ev = adapters.ctrader_depth(row, g.CT_TS_MS + i)
    e = Envelope(type=ev.type, sv=1, key=ev.key, src="ctrader-collector@x", run=g.RUN, pseq=pseq or i + 1,
                 ts_exch=ev.ts_exch, ts_event=None, ts_recv=g.RECV_US, ts_pub=g.RECV_US + 1, payload=ev.payload,
                 ts_exch_src=ev.ts_exch_src)
    return e, row


def msgs_for(envs, start_seq=1):
    return [FakeMsg(e.to_bytes(), start_seq + i, subject=e.subject) for i, e in enumerate(envs)]


class FakeSender:
    def __init__(self):
        self.sent = []          # (key, [bodies])
        self.fail_keys = set()
        self.fail_times = 0
        self.closed = False

    def send_key(self, key, bodies):
        if key in self.fail_keys or self.fail_times:
            self.fail_times = max(0, self.fail_times - 1)
            raise ConnectionError("hub down")
        self.sent.append((key, list(bodies)))
        return 1

    def close(self):
        self.closed = True


async def _inline(fn, *a):
    return fn(*a)


def make(from_seq=0, sender=None):
    sender = sender or FakeSender()
    sink = f.ForwarderSink(f.Config(from_seq=from_seq), sender, to_thread=_inline)
    c = Consumer(FakeJS([]), "MD_CTRADER", "es_forwarder", sink, nak_delay=0.001, max_nak_delay=0.001,
                 validate_fn=f._shape_only)
    return sink, sender, c


def test_body_is_byte_identical_to_the_collectors_event_hub_body():
    env, row = depth_env()
    wire = Envelope.from_bytes(env.to_bytes())
    assert f.body(wire) == json.dumps(row)          # collector/sink.py: json.dumps(record)
    assert f.partition_key(wire) == "48664595-41"
    env2, row2 = depth_env(ts_recv=False)           # also without the D5 field
    assert f.body(Envelope.from_bytes(env2.to_bytes())) == json.dumps(row2)


def test_acks_only_after_event_hub_confirmed_and_keeps_stream_order_per_key():
    sink, sender, c = make()
    envs = [depth_env(i, sid="41" if i % 2 else "10026")[0] for i in range(6)]
    sender.fail_times = 1
    msgs = msgs_for(envs)
    asyncio.run(c._handle(msgs))
    assert not any(m.acked for m in msgs) and all(m.naked for m in msgs) and sender.sent == []
    msgs = msgs_for(envs)
    asyncio.run(c._handle(msgs))
    assert all(m.acked for m in msgs)
    assert [k for k, _ in sender.sent] == ["48664595-10026", "48664595-41"]
    for key, bodies in sender.sent:
        seqs = [json.loads(b)["eventSeq"] for b in bodies]
        assert seqs == sorted(seqs) and all(json.loads(b)["symbolId"] == key.split("-")[1] for b in bodies)
    assert sink.metrics.get("events") == 6


def test_partial_failure_resends_only_what_event_hub_did_not_confirm():
    sink, sender, c = make()
    envs = [depth_env(0, sid="10026")[0], depth_env(1, sid="41")[0]]
    sender.fail_keys = set(["48664595-41"])
    msgs = msgs_for(envs)
    asyncio.run(c._handle(msgs))
    assert not any(m.acked for m in msgs)               # the whole batch is nak'ed ...
    assert [k for k, _ in sender.sent] == ["48664595-10026"]
    sender.fail_keys = set()
    msgs = msgs_for(envs)
    asyncio.run(c._handle(msgs))                        # ... and redelivered
    assert all(m.acked for m in msgs)
    assert [k for k, _ in sender.sent] == ["48664595-10026", "48664595-41"]     # 10026 not sent twice
    assert sink.metrics.get("skipped_already_sent") == 1


def test_messages_before_the_cutover_sequence_are_acked_without_sending():
    sink, sender, c = make(from_seq=11)
    envs = [depth_env(i)[0] for i in range(4)]
    msgs = msgs_for(envs, start_seq=9)                  # stream seqs 9, 10, 11, 12
    asyncio.run(c._handle(msgs))
    assert all(m.acked for m in msgs)
    assert [json.loads(b)["eventSeq"] for _, bodies in sender.sent for b in bodies] == [5023, 5024]
    assert sink.metrics.get("skipped_before_cutover") == 2


def test_spot_messages_are_not_forwarded_but_acked():
    sink, sender, c = make()
    ev = adapters.ctrader_spot("icmarketssc", 48664595, 41, 1, g.CT_TS_MS, 1.0, 2.0)
    e = Envelope(type=ev.type, sv=1, key=ev.key, src="s", run=g.RUN, pseq=1, ts_exch=ev.ts_exch, ts_event=None,
                 ts_recv=g.RECV_US, ts_pub=g.RECV_US, payload=ev.payload)
    msgs = msgs_for([e])
    asyncio.run(c._handle(msgs))
    assert msgs[0].acked and sender.sent == [] and sink.metrics.get("skipped_type") == 1


def test_out_of_range_timestamps_are_still_forwarded():
    sink, sender, c = make()
    env, _ = depth_env()
    env.ts_exch = 0                                      # a 1970 timestamp: the qdb-writer would reject it
    msgs = msgs_for([env])
    asyncio.run(c._handle(msgs))
    assert msgs[0].acked and len(sender.sent) == 1


class FakeBatch:
    def __init__(self, key, limit):
        self.partition_key, self.events, self._limit = key, [], limit

    def add(self, ev):
        if len(self.events) >= self._limit:
            raise ValueError("full")
        self.events.append(ev)


class FakeProducer:
    def __init__(self, limit):
        self.limit, self.sent, self.closed = limit, [], False

    def create_batch(self, partition_key=None):
        return FakeBatch(partition_key, self.limit)

    def send_batch(self, b):
        self.sent.append(b)

    def close(self):
        self.closed = True


def test_event_hub_sender_splits_full_batches_and_never_drops():
    p = FakeProducer(limit=2)
    s = f.EventHubSender("ns", "hub", producer=p, event_data=lambda b: b)
    assert s.send_key("k", ["a", "b", "c", "d", "e"]) == 3
    assert [b.events for b in p.sent] == [["a", "b"], ["c", "d"], ["e"]]
    assert all(b.partition_key == "k" for b in p.sent)
    with pytest.raises(ValueError):
        f.EventHubSender("ns", "hub", producer=FakeProducer(limit=0), event_data=lambda b: b).send_key("k", ["x"])


def test_config_requires_a_cutover_sequence():
    assert f.load_config(dict()).from_seq == -1
    c = f.load_config(dict(ES_FROM_SEQ="42", eventhub_namespace=" ns.servicebus.windows.net ",
                           eventhub_endpoint="hub", ES_LINGER_MS="50"))
    assert (c.from_seq, c.namespace, c.hub, c.linger_ms, c.stream, c.durable) == (
        42, "ns.servicebus.windows.net", "hub", 50.0, "MD_CTRADER", "es_forwarder")
    with pytest.raises(SystemExit):
        f.load_config(dict(ES_FROM_SEQ="x"))
    assert asyncio.run(f.run(f.Config(), sender=FakeSender())) == 2      # refuses to start without it
