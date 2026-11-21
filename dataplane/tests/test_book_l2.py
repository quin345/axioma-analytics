"""binance.book_l2: the collector derives it from its synced book and publishes it as its own type."""
import json

import pytest

from binance_collector.book import BookSync
from binance_collector.parse import Row as OldRow, parse_message
from binance_collector.sink import format_rows as old_format_rows

from .. import adapters, schema_check
from ..envelope import Envelope
from ..rows import format_rows, qdb_rows
from ..rows import arrow as fa
from ..types import subject_for
from . import golden_cases as g


def test_subject_and_stream():
    env = g.envelope("binance.book_l2")
    assert env.subject == "md.binance.book_l2.XAUUSDT"
    assert (env.type, env.key, env.ts_exch, env.ts_event) == ("binance.book_l2", "XAUUSDT:15", 1795184765097000,
                                                             1795184765099000)
    assert env.msg_id == "binance.book_l2:XAUUSDT:15"


def test_row_from_bus_is_identical_to_the_collectors_row():
    old = g.book_l2_row()
    assert old.table == "bn_book_l2"
    new = qdb_rows(Envelope.from_bytes(g.envelope("binance.book_l2").to_bytes()))
    assert [tuple(r) for r in new] == [tuple(old)]
    assert format_rows(new) == old_format_rows([old])        # identical ILP bytes
    assert new[0].columns["bid_px_1"] == 3564.5 and new[0].columns["microprice"] == old.columns["microprice"]


def test_full_ten_levels_and_empty_side_round_trip():
    sync = BookSync("XAUUSDT", 10)
    bids = [(100.0 - i, 1.0 + i) for i in range(12)]
    asks = [(101.0 + i, 2.0 + i) for i in range(12)]
    ok, _ = sync.load_snapshot(5, bids, asks)
    assert ok
    ev = parse_message(g.WS["binance.depth_update"], g.RECV_NS).depth._replace(U=5, u=6, pu=5, bids=[], asks=[])
    status, row = sync.on_event(ev)
    assert status == "applied" and "bid_px_10" in row.columns and "bid_px_11" not in row.columns
    env = _env(adapters.binance_book_l2(row), row)
    assert [tuple(r) for r in qdb_rows(env)] == [tuple(row)]
    # one side empty: no mid / microprice, sums are 0
    empty = BookSync("XAUUSDT", 10)
    empty.load_snapshot(5, [], [(101.0, 1.0)])
    _, row = empty.on_event(ev)
    assert "mid" not in row.columns and row.columns["bid_qty_sum_10"] == 0
    env = _env(adapters.binance_book_l2(row), row)
    assert schema_check.check(env.to_dict()) == []
    assert [tuple(r) for r in qdb_rows(env)] == [tuple(row)]


def _env(ev, row):
    return Envelope(type=ev.type, sv=1, key=ev.key, src="s", run="r", pseq=1, ts_exch=ev.ts_exch,
                    ts_event=ev.ts_event, ts_recv=row.columns["recv_ts"], ts_pub=row.columns["recv_ts"],
                    payload=ev.payload)


def test_schema_rejects_bad_payloads():
    d = g.envelope("binance.book_l2").to_dict()
    assert schema_check.check(d) == []
    for field in ("symbol", "final_update_id", "bids", "asks", "bid_qty_sum_10", "ask_qty_sum_10"):
        bad = json.loads(json.dumps(d))
        del bad["payload"][field]
        assert schema_check.check(bad), field
    bad = json.loads(json.dumps(d))
    bad["payload"]["bids"] = [[1.0]]
    assert schema_check.check(bad)
    bad["payload"]["bids"] = [[1.0, 2.0]] * 11            # more than 10 levels
    assert schema_check.check(bad)
    d["payload"]["extra"] = 1                              # additive fields keep sv
    assert schema_check.check(d) == []


def test_arrow_layout_has_the_quest_columns():
    t = fa.to_arrow("bn_book_l2", qdb_rows(g.envelope("binance.book_l2")))
    assert t.num_rows == 1 and fa.SPECS["bn_book_l2"].fabric_table == "market.bn_book_l2"
    assert t.column("ts_event")[0].as_py() is not None and t.column("bid_px_10")[0].as_py() is None
    assert t.column("final_update_id")[0].as_py() == 15
