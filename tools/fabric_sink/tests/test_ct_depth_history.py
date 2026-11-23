"""Kusto agg_dom -> market.ct_depth history loader: conversion, DDL, batching and verification (offline)."""
import datetime as dt
import json

import pyarrow as pa

from dataplane import adapters
from dataplane.envelope import Envelope
from dataplane.rows import qdb_rows
from dataplane.rows.arrow import SPECS, to_arrow
from dataplane.tests import golden_cases as g

from .. import ct_depth_history as h

UTC = dt.timezone.utc


def kusto_row(seq=5021, ts=dt.datetime(2026, 11, 20, 10, 0, 1, 234000, tzinfo=UTC), **kw):
    r = dict(timestamp=ts, eventSeq=seq, ctidTraderAccountId="49208255", symbolId="136", broker="acgmarkets",
             total_bid=1200.0, total_ask=400.0, best_bid=263015000.0, best_ask=263045000.0, imbalance=800.0,
             imbalance_ratio=0.5, vwap_bid=263010000.0, vwap_ask=263045000.0, vwap_spread=35000.0,
             rel_spread=0.0001, rel_vwap_spread=0.00013, bids=[[263015000, 500], [263000000, 700]],
             asks=[[263045000, 400]])
    r.update(kw)
    return r


def test_ddl_is_pk_rowstore_ignore_dup_key_page_with_unbounded_levels():
    sql = h.create_sql("ct_depth")
    assert "IF OBJECT_ID(N'market.ct_depth', N'U') IS NULL" in sql
    assert "PRIMARY KEY CLUSTERED ([account], [symbol_id], [ts], [event_seq]) WITH (IGNORE_DUP_KEY = ON)" in sql
    assert "WITH (DATA_COMPRESSION = PAGE)" in sql and "columnstore" not in sql.lower()
    assert "[bids] varchar(max)" in sql and "[ts] datetime2(6) NOT NULL" in sql and "[valid] bit" in sql
    cols = [c.name for c in h.fabric_cols("ct_depth")]
    assert cols == [n for n, _ in SPECS["ct_depth"].columns]
    assert "([account], [symbol_id], [ts], [seq])" in h.create_sql("ct_spot")
    from tools.fabric_sink.schema import create_table_sql
    for t in ("ct_depth", "ct_spot"):          # the loader's own column mapping agrees with the shipper's DDL
        sch, tab = SPECS[t].fabric_table.split(".")
        assert create_table_sql(sch, tab, h.fabric_cols(t), SPECS[t].pk) == h.create_sql(t)


def test_to_table_matches_the_live_bus_rows_for_the_same_event():
    tb, bad = h.to_table([kusto_row()])
    assert bad == 0 and tb.num_rows == 1
    assert tb.schema == pa.schema(SPECS["ct_depth"].columns)
    # the same event through the live path (collector -> bus -> rows -> arrow), ts_recv aside
    row = dict(g.CT_ROW, eventSeq=5021, total_bid=1200.0, total_ask=400.0, best_bid=263015000.0,
               best_ask=263045000.0, imbalance=800.0, imbalance_ratio=0.5, vwap_bid=263010000.0,
               vwap_ask=263045000.0, vwap_spread=35000.0, rel_spread=0.0001, rel_vwap_spread=0.00013,
               bids=[(263015000, 500), (263000000, 700)], asks=[(263045000, 400)])
    ev = adapters.ctrader_depth(row, 1795168801234)
    env = Envelope.from_bytes(Envelope(type=ev.type, sv=1, key=ev.key, src="s", run="r", pseq=1, ts_exch=ev.ts_exch,
                                       ts_event=None, ts_recv=g.RECV_US, ts_pub=g.RECV_US, payload=ev.payload,
                                       ts_exch_src=ev.ts_exch_src).to_bytes())
    live = to_arrow("ct_depth", qdb_rows(env)).to_pylist()[0]
    hist = tb.to_pylist()[0]
    for k in live:
        if k in ("ts_recv", "valid"):
            assert hist[k] is None
            continue
        assert hist[k] == live[k], k
    assert json.loads(hist["bids"]) == [[263015000, 500], [263000000, 700]]


def test_bad_timestamps_are_skipped_and_counted():
    tb, bad = h.to_table([kusto_row(ts=None), kusto_row(ts=dt.datetime(1970, 1, 1, tzinfo=UTC)), kusto_row(seq=7)])
    assert bad == 2 and tb.column("event_seq").to_pylist() == [7]


def test_dynamic_levels_given_as_text_and_null_prices():
    tb, _ = h.to_table([kusto_row(bids='[[1,2]]', asks=None, best_ask=None, vwap_ask=None)])
    r = tb.to_pylist()[0]
    assert r["bids"] == "[[1,2]]" and r["asks"] is None and r["best_ask"] is None


def test_queries_are_per_hour_and_filter_streams():
    a = dt.datetime(2026, 11, 20, 3)
    q = h.hour_query(a, a + h.HOUR, [("48664595", "41")])
    assert "timestamp >= datetime(2026-11-20T03:00:00.000000Z) and timestamp < datetime(2026-11-20T04:00:00.000000Z)" in q
    assert "(ctidTraderAccountId == '48664595' and symbolId == '41')" in q and q.startswith("{TABLE}")


class FakeKql:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def query(self, q, timeout_s=None):
        self.queries.append(q)
        if "summarize n=count()" in q:
            seen = set((r["ctidTraderAccountId"], r["symbolId"], r["eventSeq"], r["timestamp"]) for r in self.rows)
            out = dict()
            for a, s, _, _ in seen:
                out[(a, s)] = out.get((a, s), 0) + 1
            return [dict(ctidTraderAccountId=a, symbolId=s, n=n) for (a, s), n in out.items()]
        lo = q.split("timestamp >= datetime(")[1][:19]
        return [r for r in self.rows if r["timestamp"].strftime("%Y-%m-%dT%H:%M:%S") >= lo and
                r["timestamp"].strftime("%Y-%m-%dT%H") == lo[:13]]


class FakeCursor:
    def __init__(self, fab):
        self.fab = fab

    def bulkcopy_arrow(self, target, tb, **kw):
        if self.fab.fail:
            self.fab.fail -= 1
            raise RuntimeError("connection reset by peer")
        for r in tb.to_pylist():
            self.fab.table.setdefault((r["account"], r["symbol_id"], r["ts"], r["event_seq"]), r)   # IGNORE_DUP_KEY

    def close(self):
        pass


class FakeFab:
    def __init__(self):
        self.table, self.logs, self.fail = dict(), [], 0

    def cursor(self):
        return FakeCursor(self)

    def connect(self):
        pass

    def query(self, sql, params=None):
        out = dict()
        for (a, s, _, _), r in self.table.items():
            out[(a, s)] = out.get((a, s), 0) + 1
        return [(a, s, n) for (a, s), n in out.items()]

    def execute(self, sql, params=None):
        self.logs.append((sql, params))


def test_load_day_is_idempotent_retries_and_verifies(monkeypatch):
    monkeypatch.setattr("tools.fabric_sink.db.time.sleep", lambda s: None)
    day = dt.datetime(2026, 11, 20)
    rows = [kusto_row(seq=i, ts=dt.datetime(2026, 11, 20, i % 24, 5, tzinfo=UTC)) for i in range(48)]
    rows.append(dict(rows[0]))                         # an agg_dom duplicate (at-least-once)
    fab = FakeFab()
    fab.fail = 1                                       # one transient failure
    s = h.load_day(FakeKql(rows), fab, day, [], log=lambda *_: None)
    assert s["status"] == "ok" and s["streams"] == dict([("49208255-136", [48, 48])])
    assert len([q for q in fab.logs if "meta.load_log" in q[0]]) == 1
    s = h.load_day(FakeKql(rows), fab, day, [], log=lambda *_: None)        # a re-run changes nothing
    assert s["status"] == "ok" and len(fab.table) == 48
    fab.table.pop(next(iter(fab.table)))
    fab.cursor = lambda: type("C", (), dict(bulkcopy_arrow=lambda *a, **k: None, close=lambda self: None))()
    s = h.load_day(FakeKql(rows), fab, day, [], log=lambda *_: None)
    assert s["status"] == "mismatch"


def test_reused_event_seq_after_a_restart_is_kept_not_dropped():
    # Before 2026-11-20 the collector restarted eventSeq at 0: same seq, different timestamp = two events.
    day = dt.datetime(2026, 11, 10)
    rows = [kusto_row(seq=5, ts=dt.datetime(2026, 11, 10, 1, 0, tzinfo=UTC)),
            kusto_row(seq=5, ts=dt.datetime(2026, 11, 10, 7, 0, tzinfo=UTC)),       # after a restart
            kusto_row(seq=5, ts=dt.datetime(2026, 11, 10, 7, 0, tzinfo=UTC))]       # a true agg_dom duplicate
    fab = FakeFab()
    s = h.load_day(FakeKql(rows), fab, day, [], log=lambda *_: None)
    assert s["status"] == "ok" and len(fab.table) == 2
    assert s["streams"] == dict([("49208255-136", [2, 2])])


def test_verify_day_is_read_only_and_flags_gaps_not_bus_only_extras():
    day = dt.datetime(2026, 11, 20)
    rows = [kusto_row(seq=i, ts=dt.datetime(2026, 11, 20, 1, i, tzinfo=UTC)) for i in range(3)]
    kql, fab = FakeKql(rows), FakeFab()
    acct, sid = rows[0]["ctidTraderAccountId"], rows[0]["symbolId"]
    assert h.verify_day(kql, fab, day, []) == {"%s-%s" % (acct, sid): [3, 0, "GAP"]}
    for i in range(3):                                   # Fabric holds the three keys, plus a bus-only stream
        fab.table[(acct, sid, i, i)] = dict()
    fab.table[("48449283", "41", 1, 1)] = dict()
    per = h.verify_day(kql, fab, day, [])
    assert per["%s-%s" % (acct, sid)] == [3, 3, "ok"] and per["48449283-41"] == [0, 1, "extra"]
    assert not fab.logs
