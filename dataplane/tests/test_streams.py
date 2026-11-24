import asyncio
from types import SimpleNamespace

from nats.js.api import DiscardPolicy, StorageType, StoreCompression
from nats.js.errors import NotFoundError

from ..streams import (DUP_WINDOW_S, GB, GiB, STREAMS, consumer_config, diff, ensure_consumer,
                       ensure_stream, provision, stream_config, _STREAM_FIELDS)
from ..types import TYPES


def test_stream_definitions_follow_the_design():
    c = {n: stream_config(s) for n, s in STREAMS.items()}
    assert set(c) == {"MD_CTRADER", "MD_BINANCE", "OPS", "TR"}
    assert c["MD_CTRADER"].subjects == ["md.ctrader.>"] and c["MD_CTRADER"].max_bytes == 10 * GB
    assert c["MD_BINANCE"].subjects == ["md.binance.>"] and c["MD_BINANCE"].max_bytes == 200 * GiB
    assert c["OPS"].max_bytes == 1 * GB and c["TR"].max_bytes == 2 * GB
    assert c["MD_CTRADER"].max_age == c["MD_BINANCE"].max_age == 72 * 3600
    assert c["OPS"].max_age == c["TR"].max_age == 7 * 86400
    for cfg in c.values():
        assert cfg.storage == StorageType.FILE and cfg.compression == StoreCompression.S2
        assert cfg.discard == DiscardPolicy.OLD and cfg.duplicate_window == DUP_WINDOW_S == 120
    assert sum(s.max_bytes for s in STREAMS.values()) == 213 * GiB


def test_consumers_per_stream():
    names = {n: [x.durable for x in s.consumers] for n, s in STREAMS.items()}
    assert names["MD_CTRADER"] == ["qdb_writer", "fabric_shipper"]     # es_forwarder retired 2026-11-23
    assert names["MD_BINANCE"] == []   # the Rust bn-qdb-writer owns its durable
    assert names["OPS"] == names["TR"] == ["qdb_writer", "fabric_shipper"]
    for s in STREAMS.values():
        for x in s.consumers:
            cfg = consumer_config(x)
            assert cfg.ack_policy.value == "explicit" and cfg.durable_name == x.durable
            assert cfg.max_ack_pending == x.max_ack_pending and cfg.ack_wait == x.ack_wait_s
    from dataplane.streams import _ES                               # kept for dataplane/es_forwarder.py only
    assert consumer_config(_ES).filter_subject == "md.ctrader.depth.>"


def test_every_event_type_lands_in_a_stream_subject():
    import fnmatch
    for t, spec in TYPES.items():
        s = STREAMS[spec.stream]
        subj = {"binance.collector_event": "ops.binance.collector_event.X"}.get(t, f"md.{spec.venue}.{spec.kind}.X")
        assert any(fnmatch.fnmatch(subj, p.replace(".>", ".*")) for p in s.subjects), t


class FakeJS:
    """In-memory streams/consumers with JetStream-like not-found / update semantics."""

    def __init__(self):
        self.streams, self.consumers, self.calls = {}, {}, []

    async def stream_info(self, name):
        if name not in self.streams:
            raise NotFoundError()
        return SimpleNamespace(config=self.streams[name])

    async def add_stream(self, cfg):
        self.calls.append(("add_stream", cfg.name))
        self.streams[cfg.name] = cfg

    async def update_stream(self, cfg):
        self.calls.append(("update_stream", cfg.name))
        self.streams[cfg.name] = cfg

    async def consumer_info(self, stream, name):
        if (stream, name) not in self.consumers:
            raise NotFoundError()
        return SimpleNamespace(config=self.consumers[(stream, name)])

    async def add_consumer(self, stream, cfg):
        self.calls.append(("add_consumer", stream, cfg.durable_name))
        self.consumers[(stream, cfg.durable_name)] = cfg


def test_provision_is_idempotent_and_updates_drift():
    async def go():
        js = FakeJS()
        first = await provision(js)
        assert {a for _, _, a, _ in first} == {"created"} and len(first) == 4 + 6   # es_forwarder retired; MD_BINANCE has no provisioned consumer
        n = len(js.calls)
        second = await provision(js)
        assert {a for _, _, a, _ in second} == {"unchanged"} and len(js.calls) == n
        # drift is detected and repaired, not duplicated
        js.streams["OPS"].max_bytes = 5
        js.consumers[("OPS", "qdb_writer")].max_ack_pending = 1
        third = {(k, n): (a, d) for k, n, a, d in await provision(js)}
        assert third[("stream", "OPS")][0] == "updated" and "max_bytes" in third[("stream", "OPS")][1]
        assert third[("consumer", "OPS/qdb_writer")][0] == "updated"
        assert js.streams["OPS"].max_bytes == GB
    asyncio.run(go())


def test_diff_ignores_equivalent_values():
    a = stream_config(STREAMS["OPS"])
    b = stream_config(STREAMS["OPS"])
    b.subjects = list(reversed(b.subjects))
    assert diff(a, b, _STREAM_FIELDS) == {}


def test_provision_leaves_a_durable_created_at_a_chosen_start_point_alone():
    from nats.js.api import DeliverPolicy
    from ..tools.ship_durable import shipper_consumer_config

    async def go():
        js = FakeJS()
        await provision(js)
        js.consumers[("MD_BINANCE", "fabric_shipper")] = shipper_consumer_config("fabric_shipper", start_seq=227_657_337)
        n = len(js.calls)
        again = {(k, nm): (a, d) for k, nm, a, d in await provision(js)}
        assert again[("consumer", "MD_BINANCE/fabric_shipper")] == ("unchanged", {})
        assert len(js.calls) == n                                     # no update attempt the server would refuse
        # other drift on that durable is still repaired
        js.consumers[("MD_BINANCE", "fabric_shipper")].max_ack_pending = 1
        fixed = {(k, nm): (a, d) for k, nm, a, d in await provision(js)}
        assert fixed[("consumer", "MD_BINANCE/fabric_shipper")][0] == "updated"
    asyncio.run(go())
