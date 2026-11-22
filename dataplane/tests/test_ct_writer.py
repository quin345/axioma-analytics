"""P5: the qdb-writer side of the cTrader types (ct_depth / ct_spot) and their row builders."""
import asyncio
import json

from .. import adapters
from .. import qdb_writer as w
from ..consumer import Consumer
from ..envelope import Envelope
from ..rows import KEYS, format_rows, qdb_rows
from ..rows.arrow import SPECS, to_arrow
from ..rows.questdb import CT_TABLES, DDL, ct_ddl
from . import golden_cases as g
from .test_consumer import FakeJS, FakeMsg
from .test_qdb_writer import FakeQuest

# what collector/main.py:on_depth sends today: raw cTrader integers (prices x 1e5, sizes) as tuples
RAW_ROW = dict(g.CT_ROW, bids=[(263015000, 500), (263000000, 700)], asks=[(263045000, 400)],
               best_bid=263015000.0, best_ask=263045000.0)


def env_of(ev, pseq=1, recv=g.RECV_US):
    e = Envelope(type=ev.type, sv=1, key=ev.key, src="ctrader-collector@x", run=g.RUN, pseq=pseq,
                 ts_exch=ev.ts_exch, ts_event=ev.ts_event, ts_recv=recv, ts_pub=recv + 5,
                 payload=ev.payload, ts_exch_src=ev.ts_exch_src)
    return Envelope.from_bytes(e.to_bytes())          # through the wire, as a consumer sees it


def test_ct_tables_never_get_the_shadow_suffix_but_keep_the_prefix():
    cfg = w.Config(suffix="_v2")
    assert cfg.table("ct_depth") == "ct_depth" and cfg.table("ct_spot") == "ct_spot"
    assert cfg.table("bn_book_ticker") == "bn_book_ticker_v2"
    assert w.Config(prefix="zz_", suffix="_v2").table("ct_depth") == "zz_ct_depth"


def test_ddl_statements_create_ct_tables_hour_ttl_dedup():
    stmts = dict(w.ddl_statements(w.Config(suffix="_v2")))
    for t in CT_TABLES:
        ddl = stmts[t]
        assert ddl == DDL[t]
        assert "PARTITION BY HOUR TTL 47 HOURS WAL" in ddl
        assert "DEDUP UPSERT KEYS(" + ", ".join(KEYS[t]) + ")" in ddl
    assert dict(w.ddl_statements(w.Config(prefix="zz_")))["zz_ct_depth"].startswith(
        "CREATE TABLE IF NOT EXISTS zz_ct_depth (")
    assert ct_ddl("ct_spot", "x_spot").startswith("CREATE TABLE IF NOT EXISTS x_spot (")


def test_adapter_keeps_the_collectors_raw_integers_and_key_order():
    ev = adapters.ctrader_depth(RAW_ROW, g.CT_TS_MS)
    assert list(ev.payload) == list(RAW_ROW)
    assert ev.payload["bids"] == [[263015000, 500], [263000000, 700]]
    assert all(type(x) is int for lvl in ev.payload["bids"] for x in lvl)
    # the forwarded body is byte-identical to what the collector's EventHubSink sends (json.dumps(record))
    env = env_of(ev)
    assert json.dumps(env.payload) == json.dumps(RAW_ROW)


def test_ct_depth_row_builder_and_ilp():
    env = env_of(adapters.ctrader_depth(dict(RAW_ROW, ts_recv="2026-11-20T10:00:01.500000+00:00"), g.CT_TS_MS))
    (row,) = qdb_rows(env, w.Config(suffix="_v2").names)
    assert row.table == "ct_depth" and row.at_us == g.CT_TS_MS * 1000
    assert row.symbols == dict(account="49208255", symbol_id="136", broker="acgmarkets")
    assert row.columns["ts_recv"] == g.RECV_US and row.columns["event_seq"] == 5021
    assert row.columns["bids"] == "[[263015000,500],[263000000,700]]"
    assert row.columns["valid"] is True
    line = format_rows([row])
    assert line.startswith("ct_depth,account=49208255,symbol_id=136,broker=acgmarkets ")
    assert "ts_recv=%dt" % g.RECV_US in line and "event_seq=5021i" in line and "valid=t" in line
    assert line.rstrip().endswith(str(g.CT_TS_MS * 1000))


def test_ct_depth_null_prices_are_left_out_of_ilp():
    row_in = dict(RAW_ROW, best_bid=None, imbalance_ratio=None, bids=[])
    (row,) = qdb_rows(env_of(adapters.ctrader_depth(row_in, g.CT_TS_MS)))
    line = format_rows([row])
    assert "best_bid=" not in line and "imbalance_ratio=" not in line and 'bids="[]"' in line


def test_ct_spot_row_builder_and_null_sides():
    ev = adapters.ctrader_spot("icmarketssc", 48664595, 41, 1795184745700001, g.CT_TS_MS, 263015000, None)
    assert ev.key == "48664595-41-%d-1795184745700001" % g.CT_TS_MS
    (row,) = qdb_rows(env_of(ev))
    assert row.table == "ct_spot" and row.columns["bid"] == 263015000.0 and row.columns["ask"] is None
    line = format_rows([row])
    assert "ask=" not in line and "seq=1795184745700001i" in line


def test_arrow_specs_cover_every_ct_row_column():
    for ev in (adapters.ctrader_depth(RAW_ROW, g.CT_TS_MS),
               adapters.ctrader_spot("b", 1, 2, 3, g.CT_TS_MS, 1.0, 2.0)):
        rows = qdb_rows(env_of(ev))
        t = rows[0].table
        spec_cols = set(n for n, _ in SPECS[t].columns)
        have = set(["ts"]) | set(rows[0].symbols) | set(rows[0].columns)
        assert have == spec_cols, (t, have ^ spec_cols)
        tbl = to_arrow(t, rows)
        assert tbl.num_rows == 1 and tbl.column("ts_recv")[0].value == g.RECV_US
        assert set(SPECS[t].pk) <= spec_cols
    assert SPECS["ct_depth"].fabric_table == "market.ct_depth" and SPECS["ct_spot"].fabric_table == "market.ct_spot"


def test_writer_upserts_ct_rows_idempotently_and_acks_after_write():
    cfg = w.Config(suffix="_v2", probe_interval_s=0)
    q = FakeQuest(cfg)
    sink = w.QdbSink(cfg, send=q.send)
    envs = [env_of(adapters.ctrader_depth(dict(RAW_ROW, eventSeq=5021 + i, eventId="49208255-136-%d" % (5021 + i)),
                                          g.CT_TS_MS + i), pseq=i + 1) for i in range(5)]
    envs.append(env_of(adapters.ctrader_spot("acgmarkets", 49208255, 136, 9, g.CT_TS_MS, 1.0, 2.0), pseq=1))
    asyncio.run(sink.write(envs))
    asyncio.run(sink.write(envs[:3]))       # redelivery
    assert q.count("ct_depth") == 5 and q.count("ct_spot") == 1
    msgs = [FakeMsg(e.to_bytes(), i + 1, subject=e.subject) for i, e in enumerate(envs)]
    c = Consumer(FakeJS([]), "MD_CTRADER", "qdb_writer", sink)
    asyncio.run(c._handle(msgs))
    assert all(m.acked for m in msgs)
    q.fail = [503]
    msgs = [FakeMsg(e.to_bytes(), i + 1, subject=e.subject) for i, e in enumerate(envs)]
    c.nak_delay = 0.001
    asyncio.run(c._handle(msgs))
    assert not any(m.acked for m in msgs) and all(m.naked for m in msgs)


def test_ct_depth_visibility_probe_uses_account_and_symbol_id():
    cfg = w.Config(probe_interval_s=0.001)
    q = FakeQuest(cfg)
    calls = []

    def query(sql):
        calls.append(sql)
        return dict(count=1, dataset=[[1]])

    sink = w.QdbSink(cfg, send=q.send, query=query)

    async def go():
        await sink.write([env_of(adapters.ctrader_depth(RAW_ROW, g.CT_TS_MS))])
        await asyncio.gather(*sink._probes.values())
    asyncio.run(go())
    assert len(calls) == 1
    assert "FROM ct_depth WHERE" in calls[0] and "account = '49208255' AND symbol_id = '136'" in calls[0]
    assert "event_seq = 5021" in calls[0]
    assert sink._extra and sink._extra[0].columns["recv_ts"] == g.RECV_US
