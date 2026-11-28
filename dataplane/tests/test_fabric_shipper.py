"""fabric-shipper: batching, ack only after the Fabric copy, NAK on failure, ship_offset, Arrow layout of every
bn type, DDL, bridge check and the P4 gate checker. Offline: fakes for NATS and Fabric."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pyarrow as pa
import pytest

from .. import check_p4
from .. import fabric_shipper as fs
from ..consumer import Consumer
from ..envelope import Envelope
from ..metrics import Metrics
from . import golden_cases as g
from .test_consumer import FakeJS, FakeMsg

BN_TYPES = ("binance.book_ticker", "binance.agg_trade", "binance.mark_price", "binance.depth_snapshot",
            "binance.book_l5", "binance.collector_event")


class FakeWriter:
    """Stands in for Fabric: PK tables drop duplicate keys (IGNORE_DUP_KEY), heap tables use the anti-join key."""

    def __init__(self):
        self.tables = {}
        self.copies = []                 # (logical, num_rows) per call
        self.offsets = []                # (stream, consumer, seq, ts, rows)
        self.fail = []                   # queue of exceptions raised by the next copy() calls
        self.fail_offset = None
        self.order = []

    def copy(self, logical, tb):
        self.order.append(("copy", logical))
        if self.fail:
            raise self.fail.pop(0)
        self.copies.append((logical, tb.num_rows))
        key_cols = fs.fabric_pk(logical) or fs.HEAP_KEYS[logical]
        d = self.tables.setdefault(logical, {})
        for r in tb.to_pylist():
            d.setdefault(tuple(r[c] for c in key_cols), r)
        return tb.num_rows

    def record_offset(self, stream, consumer, seq, ts, rows):
        self.order.append(("offset", stream))
        if self.fail_offset:
            raise self.fail_offset
        self.offsets.append((stream, consumer, seq, ts, rows))

    def count(self, logical):
        return len(self.tables.get(logical, {}))


def cfg(**kw):
    return fs.Config(interval_s=30.0, **kw)


def env(name, pseq=1, seq=None):
    e = g.envelope(name, pseq=pseq)
    e.stream_seq = seq or 100 + pseq
    return e


def fmsg(name, pseq, delivered=1):
    e = g.envelope(name, pseq=pseq)
    return FakeMsg(e.to_bytes(), seq=100 + pseq, delivered=delivered)


def make(**kw):
    w = FakeWriter()
    return w, fs.FabricSink(cfg(**kw), "MD_BINANCE", w)


# -- Arrow layout of every type -------------------------------------------------------------------------
def test_every_bn_type_lands_in_its_table_in_the_dump_layout():
    w, sink = make()
    asyncio.run(sink.write([env(n, i + 1) for i, n in enumerate(BN_TYPES)]))
    assert sorted(w.tables) == sorted(["bn_book_ticker", "bn_agg_trade", "bn_mark_price", "bn_depth_snapshot",
                                       "bn_book_l5", "bn_collector_event"])
    assert w.count("bn_depth_snapshot") == 4            # 2 levels x 2 sides in the golden sample


def test_bn_collector_only_types_are_skipped_until_their_fabric_tables_exist():
    from dataplane.metrics import Metrics
    new = sorted(fs.NOT_SHIPPED_YET)
    assert new == ["binance.book_l20", "binance.forceorder", "binance.trading_session"]
    m = Metrics()
    tables = fs.build_tables([env(n, i + 1) for i, n in enumerate(list(BN_TYPES) + new)], m)
    assert sorted(tables) == sorted(["bn_book_ticker", "bn_agg_trade", "bn_mark_price", "bn_depth_snapshot",
                                     "bn_book_l5", "bn_collector_event"])
    assert m.get("skipped_msgs") == 3
    planned = set(fs.NOT_SHIPPED_YET.values())
    assert not planned & set(fs.TARGETS) and not planned & {t for ts in fs.STREAM_TABLES.values() for t in ts}
    w, sink = make()
    asyncio.run(sink.write([env(n, i + 1) for i, n in enumerate(new)]))
    assert w.tables == {} or not w.tables


def test_arrow_columns_use_the_dump_names_for_bn_tables():
    tables = fs.build_tables([env(n, i + 1) for i, n in enumerate(BN_TYPES)])
    cols = {t: tb.column_names for t, tb in tables.items()}
    assert cols["bn_book_ticker"] == ["ts", "event_ts", "recv_ts", "symbol", "update_id", "bid_px", "bid_qty",
                                      "ask_px", "ask_qty"]
    assert cols["bn_agg_trade"][:4] == ["ts", "event_ts", "recv_ts", "symbol"]
    assert cols["bn_depth_snapshot"] == ["ts", "recv_ts", "symbol", "snapshot_id", "side", "level", "price", "qty"]
    assert cols["bn_mark_price"] == ["ts", "recv_ts", "symbol", "mark_px", "index_px", "est_settle_px",
                                     "funding_rate", "next_funding_ts"]
    assert cols["bn_collector_event"] == ["ts", "symbol", "kind", "detail"]
    l5 = tables["bn_book_l5"]
    assert l5.num_rows == 1 and l5.column_names[:5] == ["ts", "event_ts", "recv_ts", "symbol", "final_update_id"]
    assert len(l5.column_names) == 5 + 20 + 4
    for t, tb in tables.items():                       # every column of the table layout, with its arrow type
        assert tb.schema == pa.schema(fs.fabric_columns(t)), t


def test_every_bn_table_has_ddl_with_pk_or_heap():
    for t in fs.TARGETS:
        ddl = fs.table_ddl(t, "scratch")
        assert ddl.startswith(f"IF OBJECT_ID(N'scratch.{t}'")
        if t in fs.HEAP_KEYS:
            assert "PRIMARY KEY" not in ddl
        else:
            assert "PRIMARY KEY CLUSTERED" in ddl and "IGNORE_DUP_KEY = ON" in ddl and "PAGE" in ddl
    l5 = fs.table_ddl("bn_book_l5")
    assert "[final_update_id] bigint NOT NULL" in l5 and "[bid_px_5] float" in l5 and "[symbol] varchar(32) NOT NULL" in l5
    assert "[detail] varchar(256)" in fs.table_ddl("bn_collector_event")


def test_rows_without_ts_are_dropped_not_sent():
    m = Metrics()
    e = env("binance.agg_trade")
    e.ts_exch = None
    tables = fs.build_tables([e, env("binance.book_ticker", 2)], m)
    assert list(tables) == ["bn_book_ticker"] and m.get("bad_rows") == 1


def test_unsupported_types_are_skipped_but_still_acked():
    w, sink = make()
    other = g.envelope("binance.agg_trade")
    other.type = "binance.no_such_type"               # decodable types all have a layout now: fake one without
    other.stream_seq = 7
    asyncio.run(sink.write([other]))
    assert w.copies == [] and sink.metrics.get("skipped_msgs") == 1
    assert w.offsets[0][2] == 7                        # the offset still advances


def legacy_env(type_, seq=9):
    base = g.envelope("binance.book_ticker").to_dict()
    if type_ == "binance.depth_update":
        payload = {"symbol": "BTCUSDT", "first_update_id": 10, "final_update_id": 15, "prev_final_update_id": 9,
                   "bids": [[100.0, 0.0], [99.5, 2.0]], "asks": [[100.5, 1.5]]}
    else:
        payload = {"symbol": "BTCUSDT", "final_update_id": 15, "bids": [[100.0, 1.0], [99.5, 2.0]],
                   "asks": [[100.5, 1.5]], "bid_qty_sum_10": 3.0, "ask_qty_sum_10": 1.5, "mid": 100.25,
                   "microprice": 100.2}
    e = Envelope.from_dict({**base, "type": type_, "key": "BTCUSDT:15", "payload": payload})
    e.stream_seq = seq
    return e


def test_legacy_types_ship_into_the_dump_tables_and_are_idempotent():
    w, sink = make()
    envs = [legacy_env("binance.depth_update", 1), legacy_env("binance.book_l2", 2)]
    asyncio.run(sink.write(envs))
    asyncio.run(sink.write(envs))                       # redelivery: the PK drops the duplicates
    assert sorted(w.tables) == ["bn_book_l2", "bn_depth_update"]
    assert w.count("bn_depth_update") == 3 and w.count("bn_book_l2") == 1
    assert sink.metrics.get("skipped_msgs") == 0
    du = fs.build_tables(envs[:1])["bn_depth_update"]
    assert du.column_names == ["ts", "event_ts", "recv_ts", "symbol", "first_update_id", "final_update_id",
                               "prev_final_update_id", "side", "price", "qty"]
    assert sorted(du["side"].to_pylist()) == ["ask", "bid", "bid"]
    l2 = fs.build_tables(envs[1:])["bn_book_l2"]
    assert l2.column_names[:5] == ["ts", "event_ts", "recv_ts", "symbol", "final_update_id"]
    assert len(l2.column_names) == 5 + 40 + 4 and l2["bid_qty_sum_10"][0].as_py() == 3.0
    assert l2["bid_px_3"][0].as_py() is None and l2["ask_px_1"][0].as_py() == 100.5
    assert fs.fabric_pk("bn_depth_update") == ("ts", "symbol", "final_update_id", "side", "price")
    assert fs.fabric_pk("bn_book_l2") == ("ts", "symbol", "final_update_id")
    for t in fs.LEGACY_TABLES:
        assert fs.build_tables(envs)[t].schema == pa.schema(fs.fabric_columns(t))


def test_legacy_tables_are_not_in_the_stream_layout_checked_against_questdb():
    assert not set(fs.LEGACY_TABLES) & {t for ts in fs.STREAM_TABLES.values() for t in ts}


# -- ack after copy, NAK on failure --------------------------------------------------------------------
def run_consumer(sink, batches, **kw):
    js = FakeJS(batches)
    c = Consumer(js, "MD_BINANCE", "fabric_shipper", sink, sub_factory=js.sub_factory, nak_delay=0.01,
                 fetch_timeout=0.01, **kw)
    js.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    return c


def test_batches_are_collected_until_the_interval_and_acked_after_the_copy():
    w, sink = make()
    fetches = [[fmsg("binance.agg_trade", i)] for i in range(1, 6)]    # five fetches, one message each
    flat = [m for f in fetches for m in f]
    run_consumer(sink, fetches, linger_s=30.0, max_batch_msgs=1000)    # stop() flushes what is collected
    assert w.copies == [("bn_agg_trade", 5)]                            # one copy for all five fetches
    assert all(m.acked for m in flat)
    # the ack came after the copy and after the offset record
    assert w.order == [("copy", "bn_agg_trade"), ("offset", "MD_BINANCE")]


def test_row_cap_flushes_early():
    w, sink = make()
    fetches = [[fmsg("binance.agg_trade", i)] for i in range(1, 7)]
    run_consumer(sink, fetches, linger_s=30.0, max_batch_msgs=3)
    assert [n for _, n in w.copies] == [3, 3]


def test_ack_only_after_fabric_copy_and_nak_on_failure():
    w, sink = make()
    w.fail = [RuntimeError("40613 database not currently available")]
    first = [fmsg("binance.agg_trade", 1), fmsg("binance.book_ticker", 2)]
    again = [fmsg("binance.agg_trade", 1, delivered=2), fmsg("binance.book_ticker", 2, delivered=2)]
    run_consumer(sink, [first, again], linger_s=30.0, max_batch_msgs=2)
    assert all(m.naked and not m.acked and m.nak_delay for m in first)
    assert all(m.acked for m in again)
    assert w.count("bn_agg_trade") == 1 and w.count("bn_book_ticker") == 1
    assert sink.metrics.get("copy_errors") == 1


def test_partial_failure_naks_everything_and_the_replay_is_idempotent():
    """book_ticker copied, agg_trade failed: nothing acked, the whole batch comes back, no duplicates."""
    w, sink = make()
    orig = w.copy

    def flaky(logical, tb):
        if logical == "bn_agg_trade" and not w.fail_once:
            w.fail_once = True
            raise RuntimeError("link failure")
        return orig(logical, tb)
    w.fail_once = False
    w.copy = flaky
    names = ("binance.agg_trade", "binance.book_ticker")
    first = [fmsg(n, i + 1) for i, n in enumerate(names)]
    again = [fmsg(n, i + 1, delivered=2) for i, n in enumerate(names)]
    run_consumer(sink, [first, again], linger_s=30.0, max_batch_msgs=2)
    assert all(m.naked and not m.acked for m in first)
    assert all(m.acked for m in again)
    assert w.count("bn_book_ticker") == 1 and w.count("bn_agg_trade") == 1


def test_offset_failure_means_no_ack():
    w, sink = make()
    w.fail_offset = RuntimeError("meta down")
    msgs_ = [fmsg("binance.agg_trade", 1)]
    run_consumer(sink, [msgs_], linger_s=30.0, max_batch_msgs=1)
    assert msgs_[0].naked and not msgs_[0].acked and sink.metrics.get("offset_errors") == 1


def test_redelivery_after_a_crash_between_copy_and_ack_is_idempotent():
    w, sink = make()
    b = [env(n, i + 1) for i, n in enumerate(BN_TYPES)]
    asyncio.run(sink.write(b))
    snap = {t: dict(d) for t, d in w.tables.items()}
    asyncio.run(fs.FabricSink(cfg(), "MD_BINANCE", w).write(b))        # a new process gets the same messages
    assert w.tables == snap


# -- ship_offset --------------------------------------------------------------------------------------------
def test_offset_records_stream_consumer_max_seq_ts_and_rows():
    w, sink = make()
    b = [env("binance.agg_trade", 1, seq=500), env("binance.book_ticker", 2, seq=900), env("binance.depth_snapshot", 3, seq=700)]
    asyncio.run(sink.write(b))
    (stream, consumer, seq, ts, rows), = w.offsets
    assert (stream, consumer, seq, rows) == ("MD_BINANCE", "fabric_shipper", 900, 1 + 1 + 4)
    assert ts == b[1].ts_recv                                          # ts of the message with the highest seq
    assert sink.metrics.get("last_seq") == 900 and sink.metrics.get("msgs") == 3


def test_us_to_dt_is_naive_utc():
    assert fs.us_to_dt(0) == datetime(1970, 1, 1) and fs.us_to_dt(1_500_000) == datetime(1970, 1, 1, 0, 0, 1, 500000)


# -- the real writer's SQL against a fake connection ----------------------------------------------------------
class FakeConn:
    def __init__(self):
        self.stmts, self.rowcount_for_update, self.fail_first = [], 1, 0

    def execute(self, sql):            # liveness probe
        pass


class FakeFab:
    def __init__(self, update_rowcount=1, fail_times=0):
        self.conn = FakeConn()
        self.stmts, self.update_rowcount, self.fail_times, self.connects = [], update_rowcount, fail_times, 0
        self.bulk = []

    def execute(self, sql, params=None):
        self.stmts.append((sql, params))
        return self.update_rowcount if sql.startswith("UPDATE") else 1

    def connect(self):
        self.connects += 1

    def cursor(self):
        fab = self

        class Cur:
            def bulkcopy_arrow(self, target, tb, **kw):
                if fab.fail_times:
                    fab.fail_times -= 1
                    raise RuntimeError("Communication link failure")
                fab.bulk.append((target, tb.num_rows, kw))

            def close(self):
                pass
        return Cur()


def real_writer(fab, **kw):
    w = fs.FabricWriter(cfg(**kw), fabric_cfg=object(), sleep=lambda s: None)
    w._conns = {k: fab for k in ("bn_agg_trade", "bn_collector_event", "meta", "bn_book_l5")}
    return w


def test_real_writer_bulk_copies_with_column_mappings_and_retries_a_link_failure():
    fab = FakeFab(fail_times=2)
    w = real_writer(fab)
    tb = fs.build_tables([env("binance.agg_trade")])["bn_agg_trade"]
    assert w.copy("bn_agg_trade", tb) == 1
    target, n, kw = fab.bulk[0]
    assert target == "market.bn_agg_trade" and kw["column_mappings"] == tb.schema.names and fab.connects == 0


def test_real_writer_does_not_retry_a_permanent_error():
    fab = FakeFab(fail_times=1)

    def boom(*a, **k):
        raise ValueError("String or binary data would be truncated")
    fab.cursor = lambda: SimpleNamespace(bulkcopy_arrow=boom, close=lambda: None)
    w = real_writer(fab)
    with pytest.raises(ValueError):
        w.copy("bn_agg_trade", fs.build_tables([env("binance.agg_trade")])["bn_agg_trade"])


def test_real_writer_heap_table_uses_anti_join_inserts():
    fab = FakeFab()
    w = real_writer(fab)
    tb = fs.build_tables([env("binance.collector_event")])["bn_collector_event"]
    w.copy("bn_collector_event", tb)
    (sql, params), = fab.stmts
    assert "WHERE NOT EXISTS" in sql and "market.bn_collector_event" in sql and not fab.bulk
    assert len(params) == 4 + 4 and params[1] == "XAUUSDT"


def test_real_writer_offset_updates_then_inserts_when_missing():
    fab = FakeFab(update_rowcount=0)
    w = real_writer(fab, meta_schema="scratch")
    w.record_offset("MD_BINANCE", "fabric_shipper", 42, 1_000_000, 10)
    assert fab.stmts[0][0].startswith("UPDATE scratch.ship_offset") and fab.stmts[1][0].startswith("INSERT INTO scratch.ship_offset")
    assert fab.stmts[1][1][:3] == ("MD_BINANCE", "fabric_shipper", 42)
    fab2 = FakeFab(update_rowcount=1)
    real_writer(fab2).record_offset("OPS", "fabric_shipper", 1, None, 0)
    assert len(fab2.stmts) == 1


# -- config, bridge ------------------------------------------------------------------------------------------------
def test_config_from_env():
    d = fs.load_config({})
    assert (d.streams, d.consumer, d.interval_s, d.max_msgs, d.schema) == (("MD_BINANCE", "OPS", "MD_CTRADER"), "fabric_shipper", 60.0, 100_000, "market")
    c = fs.load_config({"SHIP_STREAMS": "MD_BINANCE, MD_CTRADER", "SHIP_INTERVAL_S": "5", "SHIP_MAX_MSGS": "10"})
    assert c.streams == ("MD_BINANCE", "MD_CTRADER") and c.interval_s == 5 and c.max_msgs == 10
    with pytest.raises(SystemExit):
        fs.load_config({"SHIP_STREAMS": "TR"})
    with pytest.raises(SystemExit):
        fs.load_config({"SHIP_INTERVAL_S": "-1"})


class BridgeJS:
    def __init__(self, first_time, ack_floor=0):
        self.first_time, self.ack_floor = first_time, ack_floor

    async def stream_info(self, s):
        return SimpleNamespace(state=SimpleNamespace(messages=10, first_seq=1))

    async def consumer_info(self, s, d):
        return SimpleNamespace(config=SimpleNamespace(deliver_policy=SimpleNamespace(value="all")),
                               ack_floor=SimpleNamespace(stream_seq=self.ack_floor), num_pending=10)

    async def get_msg(self, s, seq):
        return SimpleNamespace(time=self.first_time)


def test_bridge_check_requires_the_bus_to_cover_the_dump_cutoff():
    t = datetime(2026, 11, 21, 8, 11, tzinfo=timezone.utc)
    assert asyncio.run(fs.check_bridge(BridgeJS(t), "MD_BINANCE", "fabric_shipper", "2026-11-21T13:00:00Z"))
    assert not asyncio.run(fs.check_bridge(BridgeJS(t), "MD_BINANCE", "fabric_shipper", "2026-11-21T06:00:00Z"))
    # a consumer that already acked something is past its start: no complaint
    assert asyncio.run(fs.check_bridge(BridgeJS(t, ack_floor=5), "MD_BINANCE", "fabric_shipper", "2026-11-21T06:00:00Z"))
    assert asyncio.run(fs.check_bridge(BridgeJS(t), "MD_BINANCE", "fabric_shipper", ""))


def test_streams_py_provisions_a_deliver_all_fabric_shipper_on_every_stream():
    from .. import streams
    from nats.js.api import DeliverPolicy
    for name in ("OPS", "MD_CTRADER"):   # MD_BINANCE is not shipped to Fabric since 2026-11-23
        spec = streams.STREAMS[name]
        c, = [c for c in spec.consumers if c.durable == "fabric_shipper"]
        assert streams.consumer_config(c).deliver_policy == DeliverPolicy.ALL and c.max_ack_pending == 500_000
    assert streams.STREAMS["MD_BINANCE"].consumers == []


# -- the P4 gate checker -----------------------------------------------------------------------------------------
class FakeQdb:
    def __init__(self, counts, absent=()):
        self.counts, self.absent = counts, absent        # {table: {iso hour: n}}

    def exists(self, t):
        return t not in self.absent

    def q(self, sql):
        t = sql.split(" FROM ")[1].split()[0]
        return [[k, v] for k, v in self.counts.get(t, {}).items()]


class FakeFabricQ:
    def __init__(self, counts, offsets):
        self.counts, self.offsets = counts, offsets

    def query(self, sql):
        if "ship_offset" in sql:
            return self.offsets
        t = sql.split(" FROM market.")[1].split()[0]
        return [(datetime.strptime(k[:19], "%Y-%m-%dT%H:%M:%S"), v) for k, v in self.counts.get(t, {}).items()]


NOW = datetime(2026, 11, 21, 15, 0, 30, tzinfo=timezone.utc)


def p4cfg(**kw):
    d = dict(hours=3.0, since=None, suffix="", questdb_http="x", schema="market", meta_schema="meta", margin_s=60.0,
             lag_s=300.0, interval_s=60.0, tables=["bn_book_ticker", "bn_book_l5"])
    d.update(kw)
    return SimpleNamespace(**d)


H = {"2026-11-21T12:00:00.000000Z": 100, "2026-11-21T13:00:00.000000Z": 200}
OFF = [("MD_BINANCE", "fabric_shipper", 99, datetime(2026, 11, 21, 12, 59, 0), 300, datetime(2026, 11, 21, 14, 59, 0))]


def test_check_p4_passes_on_equal_hourly_counts_and_skips_absent_tables():
    out = []
    r = check_p4.run_checks(p4cfg(), FakeQdb({"bn_book_ticker": H}, absent=("bn_book_l5",)),
                            FakeFabricQ({"bn_book_ticker": dict(H)}, OFF), NOW, out.append)
    assert r["ok"] and list(r["tables"]) == ["bn_book_ticker"] and r["window"][1] == "2026-11-21T14:58:00.000000Z"
    assert any("absent" in line for line in out) and out[-1] == "RESULT: PASS"


def test_check_p4_reports_a_missing_hour():
    short = {"2026-11-21T12:00:00.000000Z": 100, "2026-11-21T13:00:00.000000Z": 190}
    r = check_p4.run_checks(p4cfg(), FakeQdb({"bn_book_ticker": H}), FakeFabricQ({"bn_book_ticker": short}, OFF),
                            NOW, lambda *_: None)
    assert not r["ok"] and r["tables"]["bn_book_ticker"]["hour"]["examples"][0][1:] == (200, 190)


def test_check_p4_catch_up_test_since_needs_minute_equality_and_a_fresh_offset():
    m = {"2026-11-21T13:00:00.000000Z": 5, "2026-11-21T13:01:00.000000Z": 7}
    off_ok = [("MD_BINANCE", "fabric_shipper", 99, datetime(2026, 11, 21, 14, 57, 0), 300, datetime(2026, 11, 21, 14, 59, 0))]
    c = p4cfg(since="2026-11-21T13:00:00Z", tables=["bn_book_ticker"])
    r = check_p4.run_checks(c, FakeQdb({"bn_book_ticker": m}), FakeFabricQ({"bn_book_ticker": dict(m)}, off_ok), NOW, lambda *_: None)
    assert r["checks"]["catch_up"] is True and r["ok"]
    r = check_p4.run_checks(c, FakeQdb({"bn_book_ticker": m}), FakeFabricQ({"bn_book_ticker": dict(m)}, OFF), NOW, lambda *_: None)
    assert r["checks"]["catch_up"] is False                            # shipper still 2 h behind
    short = {"2026-11-21T13:00:00.000000Z": 5}
    r = check_p4.run_checks(c, FakeQdb({"bn_book_ticker": m}), FakeFabricQ({"bn_book_ticker": short}, off_ok), NOW, lambda *_: None)
    assert r["checks"]["catch_up"] is False and r["tables"]["bn_book_ticker"]["minute"]["mismatches"] == 1


# -- ship_durable: the durable is created at the message after the last shipped one ----------------------------------
def test_shipper_durable_config_starts_at_a_sequence_with_the_spec_limits():
    from nats.js.api import DeliverPolicy
    from ..tools.ship_durable import shipper_consumer_config
    c = shipper_consumer_config("fabric_shipper", start_seq=227_657_337)
    assert (c.deliver_policy, c.opt_start_seq) == (DeliverPolicy.BY_START_SEQUENCE, 227_657_337)
    assert (c.ack_wait, c.max_ack_pending, c.durable_name, c.ack_policy.value) == (600.0, 500_000, "fabric_shipper", "explicit")
    assert fs.Config().max_msgs < c.max_ack_pending                      # a flush is always below the ack window
    t = datetime(2026, 11, 23, 14, 4, tzinfo=timezone.utc)
    assert shipper_consumer_config("x", start_time=t).deliver_policy == DeliverPolicy.BY_START_TIME
    with pytest.raises(ValueError):
        shipper_consumer_config("x")


class DurableJS:
    def __init__(self, existing=False, first=10, last=100):
        self.existing, self.first, self.last, self.added = existing, first, last, []

    async def stream_info(self, s):
        return SimpleNamespace(state=SimpleNamespace(first_seq=self.first, last_seq=self.last, messages=self.last - self.first + 1))

    async def consumer_info(self, s, d):
        from nats.js.errors import NotFoundError
        if not self.existing and not self.added:
            raise NotFoundError()
        cfg = self.added[0] if self.added else SimpleNamespace(max_ack_pending=500_000, ack_wait=600.0)
        return SimpleNamespace(ack_floor=SimpleNamespace(stream_seq=0), num_pending=5, config=cfg)

    async def add_consumer(self, s, cfg):
        self.added.append(cfg)


def run_durable(js, monkeypatch, **kw):
    from ..tools import ship_durable as sd

    async def fake_connect(url, name):
        return SimpleNamespace(close=lambda: asyncio.sleep(0)), js
    monkeypatch.setattr(sd, "connect", fake_connect)
    args = dict(url="x", stream="MD_BINANCE", consumer="fabric_shipper", start_seq=50, start_time=None, apply=True)
    return asyncio.run(sd.run(**{**args, **kw}))


def test_ship_durable_dry_run_creates_nothing(monkeypatch):
    js = DurableJS()
    assert run_durable(js, monkeypatch, apply=False) == 0 and js.added == []


def test_ship_durable_creates_once_and_never_touches_an_existing_one(monkeypatch):
    js = DurableJS()
    assert run_durable(js, monkeypatch) == 0 and len(js.added) == 1 and js.added[0].opt_start_seq == 50
    old = DurableJS(existing=True)
    assert run_durable(old, monkeypatch) == 0 and old.added == []


def test_ship_durable_refuses_a_start_outside_the_retained_range(monkeypatch):
    js = DurableJS(first=10, last=100)
    assert run_durable(js, monkeypatch, start_seq=5) == 2 and js.added == []
    assert run_durable(js, monkeypatch, start_seq=101) == 0           # the next message to come is allowed
