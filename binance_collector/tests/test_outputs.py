"""Sink selection (SINK=questdb|both|bus), the bus side of the collector and the envelopes it builds."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from binance_collector import outputs
from binance_collector.book import BookSync
from binance_collector.config import load
from binance_collector.outputs import BusSink, Outputs
from binance_collector.parse import _levels, parse_message
from binance_collector.sink import Sink
from dataplane.envelope import Envelope
from dataplane.publisher import Publisher
from dataplane.tests import golden_cases as g

ROOT = Path(__file__).resolve().parents[2]


# -- config --------------------------------------------------------------------------------------------
def test_sink_defaults_to_questdb_and_is_validated():
    assert load({}).sink == "questdb"
    assert load({"SINK": ""}).sink == "questdb"
    for v in ("questdb", "both", "bus"):
        assert load({"SINK": v}).sink == v
    assert load({"SINK": " BOTH "}).sink == "both"
    with pytest.raises(SystemExit):
        load({"SINK": "nats"})
    c = load({"NATS_URL": "nats://x:1", "BUS_BUFFER_MSGS": "5", "BUS_BUFFER_MB": "1"})
    assert (c.nats_url, c.bus_buffer_msgs, c.bus_buffer_mb) == ("nats://x:1", 5, 1)


def test_questdb_mode_does_not_import_the_bus_libraries():
    import subprocess
    code = ("import sys; import binance_collector.__main__, binance_collector.outputs as o; "
            "from binance_collector.config import load; "
            "assert 'nats' not in sys.modules and 'dataplane.publisher' not in sys.modules, sorted(sys.modules)")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT)


# -- fan-out ----------------------------------------------------------------------------------------------
class FakeQdb:
    def __init__(self):
        self.rows, self.events = [], []
        self.q, self.written, self.dropped, self.skipped = [], 0, 0, 0

    def put(self, r):
        self.rows.append(r)

    def put_many(self, rs):
        self.rows += list(rs)

    def event(self, symbol, kind, detail="", at_us=None):
        self.events.append((symbol, kind, detail, at_us))


class FakeBus:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def market(self, raw, recv_ns):
        self.calls.append(("market", raw, recv_ns))

    def l5(self, row):
        self.calls.append(("l5", row))

    def snapshot(self, symbol, snap, recv_us):
        self.calls.append(("snapshot", symbol, recv_us))

    def event(self, symbol, kind, detail, at_us):
        self.calls.append(("event", symbol, kind, detail, at_us))

    def stats(self):
        return {"bus_errors": 0}


def test_outputs_questdb_only_both_and_bus_only():
    raw = g.WS["binance.book_ticker"]
    rows = parse_message(raw, g.RECV_NS).rows
    for qdb, bus in ((FakeQdb(), None), (FakeQdb(), FakeBus()), (None, FakeBus())):
        o = Outputs(qdb, bus)
        o.market(raw, g.RECV_NS, rows)
        o.snapshot("XAUUSDT", g.SNAPSHOT, g.RECV_US)
        o.event("XAUUSDT", "connect", "public")
        if qdb:
            assert qdb.rows[:1] == rows                      # direct rows unchanged
            assert [r.table for r in qdb.rows[1:]] == ["bn_depth_snapshot"] * 4
        if bus:
            assert [c[0] for c in bus.calls] == ["market", "snapshot", "event"]
            assert bus.calls[0][1:] == (raw, g.RECV_NS)
        if qdb and bus:   # both copies of an event carry the same timestamp (the gate compares them)
            assert qdb.events[0][3] == bus.calls[2][4] and qdb.events[0][3] > 0
    with pytest.raises(AssertionError):
        Outputs(None, None)


# -- the bus side: real Publisher, no network -------------------------------------------------------------
def make_bus(**over):
    cfg = load({"SINK": "bus", "BINANCE_SYMBOLS": "XAUUSDT", **over})
    return BusSink(cfg)


def drain(pub):
    return [(subj, mid, Envelope.from_bytes(data)) for subj, mid, data, *_ in pub.buffer.q]


def test_envelopes_from_real_messages_match_the_golden_samples():
    async def go():
        bus = make_bus()
        for name, raw in g.WS.items():
            bus.market(raw, g.RECV_NS)
        bus.snapshot("XAUUSDT", g.SNAPSHOT, g.RECV_US)
        bus.l5(g.book_l5_row())
        bus.event("XAUUSDT", "resync", "pu=9 != previous u=8", g.RECV_US)
        return bus
    bus = asyncio.run(go())
    md = drain(bus.md)
    assert [e.type for _, _, e in md] == ["binance.book_ticker", "binance.agg_trade", "binance.mark_price",
                                        "binance.depth_snapshot", "binance.book_l5"]      # depthUpdate: nothing
    assert [e.pseq for _, _, e in md] == [1, 2, 3, 4, 5]
    for subj, mid, env in md:
        gold = json.loads((ROOT / f"dataplane/tests/golden/{env.type}.v1.json").read_text())
        d = env.to_dict()
        for volatile in ("run", "pseq", "ts_pub"):
            d.pop(volatile), gold.pop(volatile)
        assert d == gold, env.type
        assert env.src == "binance-collector@XAUUSDT" and len(env.run) == 32
        assert mid == env.msg_id and subj == env.subject and subj.startswith("md.binance.")
        assert env.ts_recv == g.RECV_US
    ops = drain(bus.ops)
    assert [(s, e.pseq, e.payload["kind"], e.ts_recv) for s, _, e in ops] == [
        ("ops.binance.collector_event.XAUUSDT", 1, "resync", g.RECV_US)]
    assert ops[0][2].run != md[0][2].run                  # own run: pseq is contiguous per stream
    assert bus.errors == 0


def test_bus_errors_are_contained_and_counted():
    async def go():
        bus = make_bus()
        bus.market("not json", g.RECV_NS)
        bus.market(json.dumps({"e": "aggTrade"}), g.RECV_NS)          # KeyError in the adapter
        bus.snapshot("XAUUSDT", {}, 1)
        bus.l5(object())
        bus.market(g.WS["binance.agg_trade"], g.RECV_NS)              # still works afterwards
        return bus
    bus = asyncio.run(go())
    assert bus.errors == 4 and len(bus.md.buffer) == 1


def test_publish_never_blocks_and_is_bounded():
    async def go():
        bus = make_bus(BUS_BUFFER_MSGS="10")           # nothing drains: no start(), no NATS needed
        for _ in range(25):
            bus.market(g.WS["binance.agg_trade"], g.RECV_NS)
        return bus
    bus = asyncio.run(go())
    assert len(bus.md.buffer) == 10 and bus.stats()["md_dropped"] == 15
    assert bus.stats()["md_published"] == 25
    # dropped messages are visible downstream as a pseq hole
    assert [e.pseq for _, _, e in drain(bus.md)] == list(range(16, 26))


def test_collector_book_path_publishes_l5_only_when_the_top_five_changed():
    """The Collector wiring: a depth diff gives no depth_update; it gives a book_l5 row only if the top 5 changed."""
    from binance_collector.collector import Collector
    cfg = load({"SINK": "both"})
    qdb, bus = FakeQdb(), FakeBus()
    col = Collector(cfg, Outputs(qdb, bus))
    sync = col.syncs["XAUUSDT"]
    sync.on_event(parse_message(g.WS["binance.depth_update"], g.RECV_NS).depth)       # buffered
    ok, rows = sync.load_snapshot(12, _levels(g.BOOK_SNAPSHOT["bids"]), _levels(g.BOOK_SNAPSHOT["asks"]))
    assert ok
    col.sink.l5_many(rows)
    assert [c[0] for c in bus.calls] == ["l5"] and qdb.rows == rows
    nxt = json.dumps({"stream": "x", "data": {"e": "depthUpdate", "E": 1795184765199, "T": 1795184765197,
                                              "s": "XAUUSDT", "U": 16, "u": 17, "pu": 15,
                                              "b": [["3564.5", "5"]], "a": []}})
    col.on_public(nxt, g.RECV_NS)
    assert [c[0] for c in bus.calls] == ["l5", "l5"]          # no "market" call: the diff is not published
    assert [r.table for r in qdb.rows] == ["bn_book_l5", "bn_book_l5"]
    same = nxt.replace('"U": 16, "u": 17, "pu": 15', '"U": 18, "u": 19, "pu": 17')     # same top 5 again
    col.on_public(same, g.RECV_NS)
    assert [c[0] for c in bus.calls] == ["l5", "l5"] and len(qdb.rows) == 2
    assert col.syncs["XAUUSDT"].last_u == 19                  # but the book still advanced


# -- QDB_SKIP_TABLES: direct sink skips a table, the bus still gets it -----------------------------------
def test_qdb_skip_tables_config_default_and_parsing():
    assert load({}).qdb_skip_tables == ()
    assert load({"QDB_SKIP_TABLES": " bn_agg_trade, ,bn_book_l5 "}).qdb_skip_tables == ("bn_agg_trade", "bn_book_l5")


def test_qdb_skip_tables_drops_rows_counts_them_and_leaves_the_bus_alone():
    from ..sink import Sink
    raw = g.WS["binance.agg_trade"]
    rows = parse_message(raw, g.RECV_NS).rows
    assert any(r.table == "bn_agg_trade" for r in rows)
    qdb = Sink(load({"QDB_SKIP_TABLES": "bn_agg_trade"}))
    bus = FakeBus()
    o = Outputs(qdb, bus)
    o.market(raw, g.RECV_NS, rows)
    o.snapshot("XAUUSDT", g.SNAPSHOT, g.RECV_US)
    skipped = sum(r.table == "bn_agg_trade" for r in rows)
    assert "bn_agg_trade" not in {r.table for r in qdb.q}
    assert [r.table for r in qdb.q if r.table != "bn_agg_trade"].count("bn_depth_snapshot") == 4
    assert qdb.skipped == skipped and o.stats()["qdb_skipped"] == skipped
    assert bus.calls[0] == ("market", raw, g.RECV_NS)           # bus publishing unaffected
    plain = Sink(load({}))
    plain.put_many(rows)
    assert len(plain.q) == len(rows) and plain.skipped == 0


# -- direct QuestDB sink: flush settings and ordering ------------------------------------------------------
def test_flush_and_inflight_settings_from_env():
    c = load({})
    assert (c.flush_interval_s, c.flush_rows, c.bus_inflight_batches) == (1.0, 5000, 4)
    c = load({"FLUSH_INTERVAL_S": "0.5", "FLUSH_ROWS": "100", "BUS_INFLIGHT_BATCHES": "2"})
    assert (c.flush_interval_s, c.flush_rows, c.bus_inflight_batches) == (0.5, 100, 2)
    for bad in ({"FLUSH_INTERVAL_S": "0"}, {"FLUSH_ROWS": "x"}, {"BUS_INFLIGHT_BATCHES": "-1"}):
        with pytest.raises(SystemExit):
            load(bad)


def test_sink_sorts_rows_by_table_and_ts_before_sending():
    from binance_collector.parse import Row
    sink = Sink(load({}), session=object())
    bodies = []
    sink._post = lambda body: (bodies.append(body) or (204, ""))
    for t, us in (("a", 30), ("b", 5), ("a", 10), ("b", 1)):
        sink.put(Row(t, {"symbol": "X"}, {"v": 1}, us))
    assert asyncio.run(sink._flush_once())
    assert [ln.rsplit(" ", 1)[1] for ln in bodies[0].splitlines()] == ["10", "30", "1", "5"]
