"""Row builders: bus envelope -> rows must equal what binance_collector writes today."""
import json
from datetime import datetime, timedelta

import pytest

from binance_collector.parse import parse_message, snapshot_rows
from binance_collector.sink import format_rows as old_format_rows

from .. import adapters
from ..envelope import Envelope
from ..rows import KEYS, format_rows, qdb_rows, row_key
from ..rows import arrow as fa
from . import golden_cases as g


def _via_bus(raw, recv_ns):
    """raw ws message -> envelope -> bytes -> envelope -> rows (the full path)."""
    rows = []
    for ev in adapters.binance_from_ws(raw, recv_ns):
        env = Envelope(type=ev.type, sv=1, key=ev.key, src="s", run="r", pseq=1, ts_exch=ev.ts_exch,
                       ts_event=ev.ts_event, ts_recv=recv_ns // 1000, ts_pub=recv_ns // 1000,
                       payload=ev.payload)
        rows += qdb_rows(Envelope.from_bytes(env.to_bytes()))
    return rows


@pytest.mark.parametrize("name", sorted(g.WS))
def test_binance_message_gives_identical_rows(name):
    raw = g.WS[name]
    old = parse_message(raw, g.RECV_NS).rows
    new = _via_bus(raw, g.RECV_NS)
    assert [tuple(r) for r in new] == [tuple(r) for r in old]
    assert format_rows(new) == old_format_rows(old)       # identical ILP bytes


def test_depth_update_is_not_stored_or_published():
    assert parse_message(g.WS["binance.depth_update"], g.RECV_NS).rows == []
    assert adapters.binance_from_ws(g.WS["binance.depth_update"], g.RECV_NS) == []


def test_snapshot_rows_identical():
    old = snapshot_rows("XAUUSDT", g.SNAPSHOT, g.RECV_US)
    new = qdb_rows(g.envelope("binance.depth_snapshot"))
    assert [tuple(r) for r in new] == [tuple(r) for r in old]
    assert format_rows(new) == old_format_rows(old)
    assert [r.columns["level"] for r in new if r.symbols["side"] == "bid"] == [1, 2]
    assert [r.columns["price"] for r in new if r.symbols["side"] == "ask"] == [3582.0, 3582.1]


def test_collector_event_row_identical_to_sink_event():
    from binance_collector.parse import Row as OldRow
    new = qdb_rows(g.envelope("binance.collector_event"))[0]
    old = OldRow("bn_collector_event", {"symbol": "XAUUSDT", "kind": "resync"},
                 {"detail": "pu=9 != previous u=8"}, g.RECV_US)
    assert tuple(new) == tuple(old) and format_rows([new]) == old_format_rows([old])


def test_unknown_or_unsupported_ws_message_gives_no_event():
    assert adapters.binance_from_ws('{"result":null,"id":1}', g.RECV_NS) == []
    assert adapters.binance_from_ws("[1,2]", g.RECV_NS) == []


def test_book_ticker_falls_back_like_parse_message():
    raw = json.dumps({"e": "bookTicker", "u": 5, "s": "X", "b": "1", "B": "2", "a": "3", "A": "4", "T": 100})
    assert [tuple(r) for r in _via_bus(raw, g.RECV_NS)] == [tuple(r) for r in parse_message(raw, g.RECV_NS).rows]


def test_ct_depth_row():
    (r,) = qdb_rows(g.envelope("ctrader.depth"))
    assert r.table == "ct_depth" and r.at_us == 1795168801234000
    assert r.symbols == {"account": "49208255", "symbol_id": "136", "broker": "acgmarkets"}
    assert r.columns["ts_recv"] == g.RECV_US and r.columns["event_seq"] == 5021
    assert r.columns["best_bid"] == 2630.15 and r.columns["valid"] is True
    assert json.loads(r.columns["bids"]) == [[2630.15, 5.0], [2630.0, 7.0]]
    line = format_rows([r])
    assert line.startswith("ct_depth,account=49208255,symbol_id=136,broker=acgmarkets ts_recv=")
    assert f"ts_recv={g.RECV_US}t" in line and 'bids="[[2630.15,5.0],[2630.0,7.0]]"' in line
    assert line.endswith(f" {r.at_us}\n")
    # eventId is reconstructible: <account>-<symbol_id>-<event_seq>
    assert f"{r.symbols['account']}-{r.symbols['symbol_id']}-{r.columns['event_seq']}" == g.CT_ROW["eventId"]


def test_ct_depth_null_floats_are_omitted_from_ilp():
    env = g.envelope("ctrader.depth")
    env.payload = {**env.payload, "best_bid": None, "vwap_bid": None}
    line = format_rows(qdb_rows(env))
    assert "best_bid=" not in line and "vwap_bid=" not in line and "best_ask=" in line


def test_ct_spot_row():
    (r,) = qdb_rows(g.envelope("ctrader.spot"))
    assert r.table == "ct_spot" and r.columns["bid"] == 2630.15 and r.columns["seq"] == 77
    assert r.symbols["broker"] == "acgmarkets"


def test_ctrader_depth_ts_exch_parsed_from_iso_equals_exact_ms():
    a = adapters.ctrader_depth(g.CT_ROW, g.CT_TS_MS)
    b = adapters.ctrader_depth(g.CT_ROW)
    assert a.ts_exch == b.ts_exch == g.CT_TS_MS * 1000
    assert a.payload["bids"] == [[2630.15, 5.0], [2630.0, 7.0]] and a.key == "49208255-136-5021"


def test_table_names_mapping_for_shadow_tables():
    rows = qdb_rows(g.envelope("binance.book_ticker"), {"bn_book_ticker": "bn_book_ticker_v2"})
    assert rows[0].table == "bn_book_ticker_v2"


def test_row_keys_match_questdb_upsert_keys():
    for name in ("binance.book_ticker", "binance.agg_trade", "binance.book_l5",
                 "binance.depth_snapshot", "binance.mark_price", "ctrader.depth", "ctrader.spot"):
        rows = qdb_rows(g.envelope(name))
        keys = [row_key(r) for r in rows]
        assert len(set(keys)) == len(keys)                         # no collisions inside a message
        assert keys == [row_key(r) for r in qdb_rows(g.envelope(name))]   # replay -> same keys
    assert KEYS["bn_book_l5"] == ("ts", "symbol", "final_update_id")
    assert "bn_depth_update" not in KEYS and "bn_book_l2" not in KEYS
    # the keys equal the DEDUP UPSERT KEYS in binance_collector/schema.py
    from binance_collector.schema import TABLES
    for t, k in KEYS.items():
        if t in TABLES and k:
            assert f"DEDUP UPSERT KEYS({', '.join(k)})" in TABLES[t]


def test_replay_is_idempotent_under_row_keys():
    env = g.envelope("binance.depth_snapshot")
    seen = {}
    for _ in range(3):
        for r in qdb_rows(env):
            seen[row_key(r)] = r
    assert len(seen) == 4


# ---- Arrow / Fabric layout --------------------------------------------------------
def test_arrow_layouts():
    import pyarrow as pa
    t = fa.to_arrow("bn_depth_snapshot", qdb_rows(g.envelope("binance.depth_snapshot")))
    assert t.num_rows == 4
    assert t.column_names == ["ts", "ts_recv", "symbol", "snapshot_id", "side", "level", "price", "qty"]
    assert t.schema.field("ts").type == pa.timestamp("us")
    assert t["side"].to_pylist() == ["bid", "bid", "ask", "ask"]
    assert "bn_depth_update" in fa.SPECS and "bn_book_l2" in fa.SPECS       # retired types, rows/legacy.py only
    c = fa.to_arrow("ct_depth", qdb_rows(g.envelope("ctrader.depth")))
    assert c.num_rows == 1 and c["event_seq"][0].as_py() == 5021 and c["valid"][0].as_py() is True
    assert json.loads(c["asks"][0].as_py()) == [[2630.45, 4.0], [2630.6, 5.0]]
    e = fa.to_arrow("bn_collector_event", qdb_rows(g.envelope("binance.collector_event")))
    assert e.column_names == ["ts", "symbol", "kind", "detail"] and fa.SPECS["bn_collector_event"].fabric_table == "ops.collector_event"


def _us(dt):
    return (dt - datetime(1970, 1, 1)) // timedelta(microseconds=1)


def test_arrow_values_equal_questdb_row_values_for_every_type():
    time_cols = {"ts_event", "ts_recv", "next_funding_ts"}
    for name, tbl in (("binance.book_ticker", "bn_book_ticker"), ("binance.agg_trade", "bn_agg_trade"),
                      ("binance.mark_price", "bn_mark_price"), ("binance.depth_snapshot", "bn_depth_snapshot"),
                      ("ctrader.spot", "ct_spot")):
        rows = qdb_rows(g.envelope(name))
        t = fa.to_arrow(tbl, rows)
        assert t.num_rows == len(rows)
        for i, r in enumerate(rows):
            got = t.slice(i, 1).to_pylist()[0]
            assert _us(got["ts"]) == r.at_us
            for k, v in {**r.symbols, **r.columns}.items():
                k2 = {"event_ts": "ts_event", "recv_ts": "ts_recv"}.get(k, k)
                assert (_us(got[k2]) if k2 in time_cols else got[k2]) == v, (name, k2)


def test_group_by_table_maps_shadow_names_back():
    rows = qdb_rows(g.envelope("binance.book_l5"), {"bn_book_l5": "bn_book_l5_v2"})
    assert list(fa.group_by_table(rows, {"bn_book_l5": "bn_book_l5_v2"})) == ["bn_book_l5"]


def test_snapshot_keeps_only_the_top_five_levels_per_side():
    snap = {"lastUpdateId": 9, "T": 1000,
            "bids": [[str(100 - i), "1"] for i in range(1000)], "asks": [[str(101 + i), "2"] for i in range(1000)]}
    old = snapshot_rows("XAUUSDT", snap, g.RECV_US)
    ev = adapters.binance_snapshot("XAUUSDT", snap, g.RECV_US)
    assert len(old) == 10 and len(ev.payload["bids"]) == len(ev.payload["asks"]) == 5
    assert [r.columns["level"] for r in old if r.symbols["side"] == "ask"] == [1, 2, 3, 4, 5]
    assert max(r.columns["price"] for r in old if r.symbols["side"] == "bid") == 100.0
