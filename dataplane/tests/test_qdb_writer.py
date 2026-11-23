"""qdb-writer: idempotent writes, ack only after QuestDB confirmed, poison rows, gap reporting, DDL."""
import asyncio

import pytest

from binance_collector.schema import TABLES
from .. import qdb_writer as w
from ..consumer import Consumer
from ..rows import KEYS, qdb_rows, row_key
from . import golden_cases as g
from .test_consumer import FakeJS, FakeMsg


class FakeQuest:
    """Stands in for QuestDB: upserts rows by the DEDUP keys of the logical table."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.rev = {v: k for k, v in cfg.names.items()}
        self.tables = {}
        self.calls = 0
        self.fail = []          # queue of statuses to answer before behaving: int status or Exception
        self.poison = lambda row: False

    def send(self, rows):
        self.calls += 1
        if self.fail:
            f = self.fail.pop(0)
            if isinstance(f, Exception):
                raise f
            return f, "error"
        if any(self.poison(r) for r in rows):
            return 400, "bad row"
        for r in rows:
            logical = self.rev.get(r.table, r.table)
            key = row_key(r, logical) if logical in KEYS else (r.table, id(r))
            self.tables.setdefault(r.table, {})[key] = (r.at_us, tuple(sorted(r.symbols.items())),
                                                        tuple(sorted(r.columns.items())))
        return 204, ""

    def count(self, table):
        return len(self.tables.get(table, {}))


def make(suffix="_v2", **kw):
    cfg = w.Config(suffix=suffix, probe_interval_s=0, **kw)
    q = FakeQuest(cfg)
    return cfg, q, w.QdbSink(cfg, send=q.send)


def envs(names=("binance.book_ticker", "binance.agg_trade", "binance.mark_price",
                "binance.depth_snapshot", "binance.book_l5", "binance.collector_event")):
    return [g.envelope(n, pseq=i + 1) for i, n in enumerate(names)]


def test_shadow_table_names_and_row_counts():
    cfg, q, sink = make()
    asyncio.run(sink.write(envs()))
    assert sorted(q.tables) == sorted(t + "_v2" for t in TABLES)
    assert q.count("bn_book_l5_v2") == 1 and q.count("bn_depth_snapshot_v2") == 4
    assert "bn_depth_update_v2" not in q.tables and "bn_book_l2_v2" not in q.tables
    assert sink.metrics.get("rows") == 4 + 5


def test_replaying_the_same_batch_twice_gives_the_same_rows():
    cfg, q, sink = make()
    b = envs()
    asyncio.run(sink.write(b))
    first = {t: dict(rows) for t, rows in q.tables.items()}
    asyncio.run(sink.write(b))
    asyncio.run(sink.write(b[:3] + b[:2]))             # partial overlap and in-batch duplicates
    assert q.tables == first
    assert sink.metrics.get("rows") > sum(len(v) for v in first.values())      # it did write again


def test_suffix_and_prefix_empty_means_production_names():
    cfg, q, sink = make(suffix="")
    asyncio.run(sink.write(envs()[:1]))
    assert list(q.tables) == ["bn_book_ticker"]
    cfg, q, sink = make(suffix="", prefix="zz_p3_")
    asyncio.run(sink.write(envs()[:1]))
    assert list(q.tables) == ["zz_p3_bn_book_ticker"]


def test_server_error_raises_and_a_retry_is_safe():
    cfg, q, sink = make()
    q.fail = [503]
    with pytest.raises(RuntimeError):
        asyncio.run(sink.write(envs()))
    q.fail = [ConnectionError("refused")]
    with pytest.raises(RuntimeError):
        asyncio.run(sink.write(envs()))
    assert sink.metrics.get("write_errors") == 2
    asyncio.run(sink.write(envs()))
    assert q.count("bn_book_ticker_v2") == 1


def test_poison_row_is_isolated_and_the_rest_written():
    cfg, q, sink = make()
    q.poison = lambda r: r.table == "bn_agg_trade_v2"
    asyncio.run(sink.write(envs()))
    assert sink.metrics.get("bad_rows") == 1
    assert q.count("bn_book_ticker_v2") == 1 and q.count("bn_book_l5_v2") == 1 and q.count("bn_agg_trade_v2") == 0


def test_unsupported_type_and_broken_payload_do_not_stall():
    cfg, q, sink = make()
    ct = g.envelope("ctrader.spot")
    ct.type = "ctrader.nothing"
    broken = g.envelope("binance.agg_trade", pseq=9)
    del broken.payload["price"]
    asyncio.run(sink.write([ct, broken] + envs()[:1]))
    assert (sink.metrics.get("skipped_msgs"), sink.metrics.get("bad_msgs")) == (1, 1)
    assert q.count("bn_book_ticker_v2") == 1


def test_legacy_depth_update_and_book_l2_messages_are_skipped_not_written():
    """Messages of the retired types may still sit in the 72 h stream: they decode and are acked unwritten."""
    cfg, q, sink = make()
    es = envs(("binance.book_ticker",))
    for t in ("binance.depth_update", "binance.book_l2"):
        e = g.envelope("binance.book_ticker", pseq=7)
        e.type = t
        es.append(e)
    asyncio.run(sink.write(es))
    assert sink.metrics.get("skipped_msgs") == 2 and sorted(q.tables) == ["bn_book_ticker_v2"]


def test_bookkeeping_rows_ride_along_and_survive_a_failed_write():
    cfg, q, sink = make()
    vis = w.Row("dp_visibility", {"target": "t"}, {"recv_ts": 1, "latency_us": 5}, 10)
    sink.add_extra([vis])
    q.fail = [500]
    with pytest.raises(RuntimeError):
        asyncio.run(sink.write(envs()[:1]))
    asyncio.run(sink.write(envs()[:1]))
    assert q.count("dp_visibility") == 1


def test_consumer_acks_only_after_questdb_confirmed_and_naks_on_failure():
    cfg, q, sink = make()
    q.fail = [503]
    batch = [FakeMsg(e.to_bytes(), seq=100 + e.pseq) for e in envs(("binance.agg_trade", "binance.book_ticker"))]
    again = [FakeMsg(e.to_bytes(), seq=100 + e.pseq, delivered=2) for e in envs(("binance.agg_trade", "binance.book_ticker"))]
    js = FakeJS([batch, again])
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=js.sub_factory, nak_delay=0.01, fetch_timeout=0.01)
    js.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert all(m.naked and not m.acked for m in batch)           # QuestDB failed: nothing acked
    assert all(m.acked for m in again)
    assert q.count("bn_agg_trade_v2") == 1 and q.count("bn_book_ticker_v2") == 1


def test_writer_restart_redelivery_does_not_duplicate():
    """Crash between the write and the ack: the whole batch comes back and the tables do not change."""
    cfg, q, sink = make()
    b = envs()
    asyncio.run(sink.write(b))
    snapshot = {t: dict(r) for t, r in q.tables.items()}
    sink2 = w.QdbSink(cfg, send=q.send)                          # a new process
    asyncio.run(sink2.write(b))
    assert q.tables == snapshot


# -- gap detection ------------------------------------------------------------------------------------------
class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_gap_is_reported_only_after_the_grace_period_and_only_if_it_stays_open():
    clk = Clock()
    rep = w.GapReporter(30, clock=clk)
    for p in (1, 2, 3):
        rep.observe("s", "r", p)
    assert rep.observe("s", "r", 7)[0] == "gap"                  # 4..6 missing
    assert rep.observe("s", "r", 5)[0] == "late"                 # 5 arrives late: 4 and 6 remain
    assert rep.due() == []
    clk.t = 31
    assert rep.due() == [("s", "r", 4, 4), ("s", "r", 6, 6)]
    clk.t = 100
    assert rep.due() == []                                       # reported once
    rep.observe("s", "r", 4)                                     # late fill after the report: no new report
    clk.t = 200
    assert rep.due() == []
    assert rep.open_count() == 1


def test_gap_that_fills_in_within_grace_is_never_reported():
    clk = Clock()
    rep = w.GapReporter(30, clock=clk)
    rep.observe("s", "r", 1)
    rep.observe("s", "r", 4)
    clk.t = 10
    assert rep.due() == []
    rep.observe("s", "r", 2)
    rep.observe("s", "r", 3)
    clk.t = 100
    assert rep.due() == [] and rep.open_count() == 0


def test_runs_are_tracked_separately_and_new_run_starts_clean():
    clk = Clock()
    rep = w.GapReporter(0, clock=clk)
    rep.observe("s", "run1", 1)
    rep.observe("s", "run2", 1)                                  # collector restarted: new run, no gap
    rep.observe("s", "run2", 2)
    clk.t = 1
    assert rep.due() == []


def test_gap_through_the_consumer_is_logged_and_reported():
    cfg, q, sink = make()
    clk = Clock()
    rep = w.GapReporter(5, clock=clk)
    batch = [FakeMsg(g.envelope("binance.agg_trade", pseq=p).to_bytes(), seq=p) for p in (1, 2, 5)]
    js = FakeJS([batch])
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=js.sub_factory, fetch_timeout=0.01, gaps=rep)
    js.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert c.metrics.get("gaps") == 1 and c.metrics.get("gap_msgs") == 2
    clk.t = 6
    assert rep.due() == [(g.SRC, g.RUN, 3, 4)]


# -- tables and config -----------------------------------------------------------------------------------------
def test_ddl_is_the_collectors_ddl_under_the_shadow_names():
    cfg = w.Config(suffix="_v2")
    stmts = dict(w.ddl_statements(cfg))
    for t, ddl in TABLES.items():
        got = stmts[t + "_v2"]
        want = ddl.replace(f"EXISTS {t} (", f"EXISTS {t}_v2 (", 1)
        if t == "bn_collector_event":
            want += " DEDUP UPSERT KEYS(ts, symbol, kind)"
        assert got == want
    assert {"dp_gap", "dp_visibility", "dp_writer_event"} <= set(stmts)
    assert "DEDUP UPSERT KEYS(ts, src, run, from_pseq)" in stmts["dp_gap"]
    assert "from_pseq LONG" in stmts["dp_gap"] and "to_pseq LONG" in stmts["dp_gap"]
    cfg = w.Config(suffix="", event_dedup=False)
    assert dict(w.ddl_statements(cfg))["bn_collector_event"] == TABLES["bn_collector_event"]
    assert "zz_p3_dp_gap" in dict(w.ddl_statements(w.Config(prefix="zz_p3_")))


def test_load_config():
    c = w.load_config({"TABLE_SUFFIX": "_v2", "WRITER_CONSUMERS": "A:x, B:y", "QUESTDB_HTTP": "http://h:1/"})
    assert (c.suffix, c.prefix, c.consumers, c.questdb_http) == ("_v2", "", (("A", "x"), ("B", "y")), "http://h:1")
    d = w.load_config({})
    assert d.suffix == "" and d.consumers == (("MD_BINANCE", "qdb_writer"), ("OPS", "qdb_writer"),
                                              ("MD_CTRADER", "qdb_writer"))


def test_exclude_streams_leaves_md_binance_to_the_rust_writer():
    # default: nothing excluded, today's set
    assert w.load_config({"WRITER_EXCLUDE_STREAMS": ""}).consumers == w.load_config({}).consumers
    c = w.load_config({"WRITER_EXCLUDE_STREAMS": "MD_BINANCE"})
    assert c.consumers == (("OPS", "qdb_writer"), ("MD_CTRADER", "qdb_writer"))
    c = w.load_config({"WRITER_EXCLUDE_STREAMS": " MD_BINANCE , OPS ", "WRITER_CONSUMERS": "MD_BINANCE:a,OPS:b,TR:c"})
    assert c.consumers == (("TR", "c"),)
    with pytest.raises(SystemExit, match="MD_BINANCEE"):            # a typo must not keep two writers on the stream
        w.load_config({"WRITER_EXCLUDE_STREAMS": "MD_BINANCEE"})
    with pytest.raises(SystemExit, match="every stream"):
        w.load_config({"WRITER_EXCLUDE_STREAMS": "MD_BINANCE,OPS,MD_CTRADER"})


def test_excluded_stream_gets_no_consumer(monkeypatch):
    """run() looks up and starts consumers only for the configured pairs: with MD_BINANCE excluded the
    writer never touches the MD_BINANCE durable."""
    cfg = w.load_config({"WRITER_EXCLUDE_STREAMS": "MD_BINANCE"})
    assert "MD_BINANCE" not in {s for s, _ in cfg.consumers}
    started = []

    class StopAtInfo(Exception):
        pass

    class JS:
        async def consumer_info(self, stream, durable):
            started.append((stream, durable))
            raise StopAtInfo

    class NC:
        def jetstream(self):
            return JS()

        async def close(self):
            pass

    async def fake_connect(cfg_, stop):
        return NC()

    monkeypatch.setattr(w, "ensure_tables", lambda cfg_: None)
    monkeypatch.setattr(w, "connect", fake_connect)
    with pytest.raises(StopAtInfo):
        asyncio.run(w.run(cfg))
    assert started == [("OPS", "qdb_writer")]


def test_qdb_skip_acks_without_writing_only_the_named_symbol_and_table():
    skip = w.parse_skip("btcusdt:bn_agg_trade")
    assert skip == frozenset({("BTCUSDT", "bn_agg_trade")})
    assert w.load_config({"QDB_SKIP": "BTCUSDT:bn_agg_trade, XAUUSDT:bn_mark_price"}).skip == \
        frozenset({("BTCUSDT", "bn_agg_trade"), ("XAUUSDT", "bn_mark_price")})
    # retired tables (an old env file) still parse
    assert w.load_config({"QDB_SKIP": "BTCUSDT:bn_depth_update"}).skip == frozenset({("BTCUSDT", "bn_depth_update")})
    assert w.load_config({}).skip == frozenset()
    for bad in ("bn_agg_trade", "BTCUSDT:nope", ":bn_book_l5"):
        with pytest.raises(SystemExit):
            w.parse_skip(bad)
    es = envs()
    sym = qdb_rows(es[1], w.Config(suffix="_v2").names)[0].symbols["symbol"]
    # matching symbol: agg_trade not written, everything else is
    cfg, q, sink = make(skip=w.parse_skip(f"{sym}:bn_agg_trade"))
    asyncio.run(sink.write(es))
    assert q.count("bn_agg_trade_v2") == 0
    assert sorted(q.tables) == sorted(t + "_v2" for t in TABLES if t != "bn_agg_trade")
    assert sink.metrics.get("skipped_rows") == 1 and sink.metrics.get("msgs") == len(es)
    # other symbol / other table in the skip list: nothing is dropped
    for spec in ("ZZZUSDT:bn_agg_trade", f"{sym}:bn_book_l5"):
        cfg, q, sink = make(skip=w.parse_skip(spec))
        asyncio.run(sink.write(es))
        assert q.count("bn_agg_trade_v2") == 1
    # a batch of only skipped messages makes no QuestDB write at all (the consumer then acks it)
    cfg, q, sink = make(skip=w.parse_skip(f"{sym}:bn_agg_trade"))
    asyncio.run(sink.write([es[1]]))
    assert q.calls == 0 and sink.metrics.get("skipped_rows") == 1


def test_visibility_probe_records_latency_row():
    cfg = w.Config(suffix="_v2", probe_interval_s=0.001)
    q = FakeQuest(cfg)
    calls = []

    def query(sql):
        calls.append(sql)
        return {"count": 1 if len(calls) > 1 else 0, "dataset": [[1]] if len(calls) > 1 else []}

    sink = w.QdbSink(cfg, send=q.send, query=query)

    async def go():
        await sink.write(envs(("binance.book_ticker",)))
        await sink._probe
        assert len(calls) == 2 and "bn_book_ticker_v2" in calls[0] and "update_id = 12179792477312" in calls[0]
        assert len(sink.latencies) == 1 and sink.visibility_ms() is not None
        await sink.write(envs(("binance.mark_price",)))        # the probe row is written with the next batch
    asyncio.run(go())
    assert q.count("dp_visibility") == 1


def test_write_sends_one_request_per_table_sorted_by_ts():
    cfg, q, sink = make()
    sent = []
    orig = q.send

    def send(rows):
        sent.append([(r.table, r.at_us) for r in rows])
        return orig(rows)
    sink._send = send
    es = [g.envelope("binance.book_ticker", pseq=i + 1) for i in range(3)] + \
         [g.envelope("binance.agg_trade", pseq=10 + i) for i in range(2)]
    asyncio.run(sink.write(es))
    tables = [x[0][0] for x in sent]
    assert len(tables) == len(set(tables)) == 2                                       # one request per table
    for x in sent:
        assert len({t for t, _ in x}) == 1 and [u for _, u in x] == sorted(u for _, u in x)
    assert sink.metrics.get("commits.bn_book_ticker_v2") == 1 and sink.metrics.get("commits.bn_agg_trade_v2") == 1


def test_write_rows_sorts_each_table_and_chunks_by_batch_rows():
    cfg, q, sink = make(chunk_rows=3)
    sent = []
    sink._send = lambda rows: (sent.append([r.at_us for r in rows]) or (204, ""))
    rows = [w.Row("t", {}, {"a": 1}, us) for us in (5, 3, 9, 1, 7)] + [w.Row("u", {}, {"a": 1}, 2)]
    asyncio.run(sink.write_rows(rows))
    assert sent == [[1, 3, 5], [7, 9], [2]]
    assert sink.metrics.get("commits.t") == 2 and sink.metrics.get("commits.u") == 1


def _fetches(n_fetch, per):
    return [[FakeMsg(g.envelope("binance.agg_trade", pseq=per * f + i).to_bytes(), seq=1000 * f + i)
             for i in range(1, per + 1)] for f in range(n_fetch)]


def test_consumer_with_linger_makes_one_commit_per_table_for_many_fetches():
    cfg, q, sink = make()
    fetches = _fetches(4, 5)
    js = FakeJS(fetches)
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=js.sub_factory, nak_delay=0.01,
                 fetch_timeout=0.01, linger_s=30.0)
    js.cons = c                  # stops at the first empty fetch, which flushes what is collected
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert q.calls == 1 and sink.metrics.get("commits.bn_agg_trade_v2") == 1
    assert all(m.acked for f in fetches for m in f)


def test_linger_failure_of_the_post_acks_nothing():
    cfg, q, sink = make()
    q.fail = [503]
    fetches = _fetches(2, 2)
    js = FakeJS(list(fetches))
    c = Consumer(js, "MD_BINANCE", "qdb_writer", sink, sub_factory=js.sub_factory, nak_delay=0.01,
                 fetch_timeout=0.01, linger_s=30.0)
    js.cons = c
    asyncio.run(asyncio.wait_for(c.run(), 5))
    assert all(m.naked and not m.acked for f in fetches for m in f)


def test_linger_config_from_env():
    d = w.load_config({})
    assert (d.linger_ms, d.chunk_rows, d.max_batch_msgs) == (150.0, 20_000, 15_000)
    c = w.load_config({"QDB_LINGER_MS": "40", "QDB_BATCH_ROWS": "5000"})
    assert (c.linger_ms, c.chunk_rows, c.max_batch_msgs) == (40.0, 5000, 5000)
    assert w.load_config({"QDB_LINGER_MS": "0"}).linger_ms == 0
    for bad in ({"QDB_LINGER_MS": "-1"}, {"QDB_LINGER_MS": "x"}, {"QDB_BATCH_ROWS": "0"}, {"QDB_BATCH_ROWS": "a"}):
        with pytest.raises(SystemExit):
            w.load_config(bad)
