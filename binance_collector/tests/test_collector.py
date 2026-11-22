"""Offline tests: parsing, book sync, ILP formatting, DDL."""
import json
import pytest

from binance_collector.book import BookSync, LocalBook, compare_top, shadow_from_snapshot
from binance_collector.parse import DepthEvent, parse_message, snapshot_rows
from binance_collector.schema import TABLES
from binance_collector.sink import format_row, format_rows
from binance_collector.parse import Row

RECV_NS = 1_795_184_745_700_123_456


def wrap(stream, d):
    return json.dumps({"stream": stream, "data": d})


# ---- parsing -----------------------------------------------------------------
def test_parse_book_ticker():
    p = parse_message(wrap("xauusdt@bookTicker", {
        "e": "bookTicker", "u": 12179792477312, "s": "XAUUSDT", "b": "3581.95", "B": "41.313",
        "a": "3581.96", "A": "32.413", "T": 1795184745636, "E": 1795184745637, "st": 1}), RECV_NS)
    r = p.rows[0]
    assert p.kind == "bookTicker" and r.table == "bn_book_ticker" and r.symbols == {"symbol": "XAUUSDT"}
    assert r.at_us == 1795184745636000          # ts = T
    assert r.columns["event_ts"] == 1795184745637000
    assert r.columns["recv_ts"] == RECV_NS // 1000
    assert r.columns["update_id"] == 12179792477312 and r.columns["bid_px"] == 3581.95
    assert r.columns["ask_qty"] == 32.413


def test_parse_agg_trade():
    p = parse_message(json.dumps({"e": "aggTrade", "E": 1795184783301, "a": 109841043, "s": "XAUUSDT",
                                  "p": "3578.52", "q": "0.838", "nq": "0.838", "f": 252111133,
                                  "l": 252111134, "T": 1795184783151, "m": True, "st": 1}), RECV_NS)
    r = p.rows[0]
    assert r.table == "bn_agg_trade" and r.at_us == 1795184783151000
    assert r.columns["event_ts"] == 1795184783301000
    assert r.columns["agg_id"] == 109841043 and r.columns["price"] == 3578.52
    assert (r.columns["first_trade_id"], r.columns["last_trade_id"]) == (252111133, 252111134)
    assert r.columns["is_buyer_maker"] is True


def test_parse_mark_price_uses_event_time():
    p = parse_message(wrap("xauusdt@markPrice@1s", {
        "e": "markPriceUpdate", "E": 1795184800000, "s": "XAUUSDT", "p": "3580.1", "P": "3577.6",
        "i": "3578.3", "r": "0.00002485", "T": 1795190400000}), RECV_NS)
    r = p.rows[0]
    assert r.table == "bn_mark_price" and r.at_us == 1795184800000000
    assert r.columns["mark_px"] == 3580.1 and r.columns["index_px"] == 3578.3
    assert r.columns["est_settle_px"] == 3577.6 and r.columns["funding_rate"] == 0.00002485
    assert r.columns["next_funding_ts"] == 1795190400000000


def test_parse_depth_update_gives_an_event_but_no_rows():
    p = parse_message(wrap("xauusdt@depth@100ms", {
        "e": "depthUpdate", "E": 1795184765099, "T": 1795184765097, "s": "XAUUSDT", "U": 10, "u": 15,
        "pu": 9, "b": [["3564.54", "0.000"], ["3564.50", "2"]], "a": [["3570", "1.5"]]}), RECV_NS)
    assert p.kind == "depth" and p.depth.u == 15 and p.depth.pu == 9
    assert p.rows == []            # bn_depth_update is no longer written; the diff only feeds BookSync
    assert p.depth.bids == [(3564.54, 0.0), (3564.5, 2.0)] and p.depth.asks == [(3570.0, 1.5)]


def test_parse_unknown_and_snapshot_rows():
    assert parse_message('{"result":null,"id":1}', RECV_NS).kind is None
    rows = snapshot_rows("XAUUSDT", {"lastUpdateId": 7, "T": 1000, "bids": [["1", "2"], ["3", "4"]],
                                     "asks": [["5", "1"], ["6", "1"]]}, 5)
    bids = [r for r in rows if r.symbols["side"] == "bid"]
    assert [(r.columns["level"], r.columns["price"]) for r in bids] == [(1, 3.0), (2, 1.0)]
    assert rows[0].at_us == 1_000_000 and rows[0].columns["snapshot_id"] == 7
    big = {"lastUpdateId": 8, "T": 1000, "bids": [[str(500 - i), "1"] for i in range(1000)],
           "asks": [[str(501 + i), "1"] for i in range(1000)]}
    rows = snapshot_rows("XAUUSDT", big, 5)          # 1000 levels per side in, top 5 per side stored
    assert len(rows) == 10 and {r.columns["level"] for r in rows} == {1, 2, 3, 4, 5}


# ---- book sync ---------------------------------------------------------------
def ev(U, u, pu, bids=(), asks=(), T=1000):
    return DepthEvent("XAUUSDT", T, T + 1, U, u, pu, list(bids), list(asks), 5)


SNAP_B = [(100.0, 1.0), (99.0, 2.0)]
SNAP_A = [(101.0, 1.0), (102.0, 3.0)]


def test_snapshot_alignment_drops_old_and_requires_overlap():
    s = BookSync("XAUUSDT")
    for e in (ev(1, 5, 0), ev(6, 10, 5, bids=[(100.0, 9.0)]), ev(11, 14, 10, asks=[(101.0, 0.0)])):
        assert s.on_event(e)[0] == "buffered"
    ok, rows = s.load_snapshot(8, SNAP_B, SNAP_A)   # drops u=5; 6<=8<=10 applies
    assert ok and s.synced and s.last_u == 14 and len(rows) == 2
    assert s.book.top("bid", 1) == [(100.0, 9.0)]
    assert s.book.top("ask", 1) == [(102.0, 3.0)]   # qty 0 deleted the 101 level


def test_snapshot_too_old_is_rejected_and_buffer_kept():
    s = BookSync("XAUUSDT")
    s.on_event(ev(20, 25, 19))
    ok, rows = s.load_snapshot(10, SNAP_B, SNAP_A)   # first U=20 > L=10
    assert not ok and not s.synced and len(s.buffer) == 1
    ok, _ = s.load_snapshot(22, SNAP_B, SNAP_A)
    assert ok and s.last_u == 25


def test_empty_buffer_then_first_live_event_checked():
    s = BookSync("XAUUSDT")
    assert s.load_snapshot(50, SNAP_B, SNAP_A) == (True, [])
    assert s.on_event(ev(40, 45, 39))[0] == "dropped"      # u < L
    status, row = s.on_event(ev(46, 55, 45, bids=[(100.5, 1.0)]))
    assert status == "applied" and row.columns["bid_px_1"] == 100.5


def test_pu_gap_triggers_resync():
    s = BookSync("XAUUSDT")
    s.load_snapshot(10, SNAP_B, SNAP_A)
    assert s.on_event(ev(8, 12, 7))[0] == "applied"
    epoch = s.epoch
    status, _ = s.on_event(ev(14, 16, 13))                  # pu 13 != 12
    assert status == "gap" and not s.synced and s.epoch == epoch + 1
    assert "pu=13" in s.gap_reason and len(s.buffer) == 1   # offending event kept for next snapshot
    ok, _ = s.load_snapshot(15, SNAP_B, SNAP_A)             # 14<=15<=16
    assert ok and s.last_u == 16


def test_l5_row_top_n_and_microprice():
    s = BookSync("XAUUSDT", levels=2)
    bids = [(100.0 - i, 1.0 + i) for i in range(5)]
    asks = [(101.0 + i, 2.0 + i) for i in range(5)]
    s.load_snapshot(1, bids, asks)
    status, row = s.on_event(ev(1, 2, 0, T=2000))
    assert status == "applied"
    c = row.columns
    assert row.table == "bn_book_l5" and row.at_us == 2_000_000 and c["event_ts"] == 2_001_000
    assert (c["bid_px_1"], c["bid_px_2"], c["ask_px_2"]) == (100.0, 99.0, 102.0)
    assert "bid_px_3" not in c
    assert c["bid_qty_sum_5"] == 1.0 + 2.0 and c["ask_qty_sum_5"] == 2.0 + 3.0
    assert c["mid"] == 100.5
    assert abs(c["microprice"] - (101.0 * 1.0 + 100.0 * 2.0) / 3.0) < 1e-12


def test_shadow_and_compare():
    local = BookSync("XAUUSDT")
    local.load_snapshot(10, SNAP_B, SNAP_A)
    local.start_tap()
    local.on_event(ev(8, 12, 7, bids=[(100.0, 5.0)]))
    local.on_event(ev(13, 14, 12, asks=[(101.0, 0.0)]))
    tapped = local.stop_tap()
    # newer REST snapshot taken at L=12 reflecting the first event
    shadow, last = shadow_from_snapshot(12, [(100.0, 5.0), (99.0, 2.0)], SNAP_A, tapped)
    assert last == 14 and compare_top(local.book, shadow) == []
    bad, _ = shadow_from_snapshot(12, [(100.0, 6.0), (99.0, 2.0)], SNAP_A, tapped)
    assert compare_top(local.book, bad) == ["bid levels differ at [1]"]
    assert shadow_from_snapshot(5, SNAP_B, SNAP_A, [ev(30, 31, 29)]) is None


def test_localbook_zero_removes():
    b = LocalBook.from_snapshot([(1.0, 1.0)], [(2.0, 1.0)])
    b.apply([(1.0, 0.0)], [])
    assert b.top("bid", 5) == []


# ---- ILP formatting ----------------------------------------------------------
def test_ilp_line_types_and_timestamp():
    row = Row("bn_agg_trade", {"symbol": "XAUUSDT"},
              {"event_ts": 5, "recv_ts": 6, "agg_id": 7, "price": 1.5, "is_buyer_maker": False,
               "qty": None}, 1234)
    assert format_row(row) == "bn_agg_trade,symbol=XAUUSDT event_ts=5t,recv_ts=6t,agg_id=7i,price=1.5,is_buyer_maker=f 1234"


def test_ilp_escaping():
    row = Row("t b", {"sy,m": "a b=c\\"}, {"detail": 'he said "hi"\n\\'}, 1)
    assert format_row(row) == 't\\ b,sy\\,m=a\\ b\\=c\\\\ detail="he said \\"hi\\"\\n\\\\" 1'
    assert "\n" not in format_row(row)


def test_ilp_skips_non_finite_and_batches():
    r = Row("t", {"symbol": "X"}, {"a": float("nan"), "b": float("inf"), "c": 1.0}, 2)
    assert format_row(r) == "t,symbol=X c=1.0 2"
    assert format_rows([r, r]).count("\n") == 2


# ---- DDL ---------------------------------------------------------------------
EXPECTED_KEYS = {
    "bn_book_ticker": "ts, symbol, update_id",
    "bn_agg_trade": "ts, symbol, agg_id",
    "bn_depth_snapshot": "ts, symbol, snapshot_id, side, level",
    "bn_book_l5": "ts, symbol, final_update_id",
    "bn_mark_price": "ts, symbol",
}


def test_ddl_dedup_keys_and_layout():
    assert set(TABLES) == set(EXPECTED_KEYS) | {"bn_collector_event"}
    for name, keys in EXPECTED_KEYS.items():
        ddl = TABLES[name]
        assert f"DEDUP UPSERT KEYS({keys})" in ddl, name
        part = "HOUR TTL 47 HOURS"          # every table since P9 (D8)
        assert f"TIMESTAMP(ts) PARTITION BY {part} WAL" in ddl and ddl.startswith(f"CREATE TABLE IF NOT EXISTS {name} ")
    assert "DEDUP" not in TABLES["bn_collector_event"]
    assert "bn_depth_update" not in TABLES and "bn_book_l2" not in TABLES
    l5 = TABLES["bn_book_l5"]
    for col in ("bid_px_1", "bid_px_5", "ask_qty_5", "bid_qty_sum_5", "ask_qty_sum_5", "microprice", "mid"):
        assert f"{col} DOUBLE" in l5
    assert "bid_px_6" not in l5


def test_book_levels_config_default_and_range():
    from binance_collector.config import load
    assert load({}).book_levels == 5
    for bad in ("0", "6", "10"):
        with pytest.raises(SystemExit):
            load({"BOOK_LEVELS": bad})


def test_l5_emitted_only_when_the_top_five_change_and_always_after_a_resync():
    s = BookSync("XAUUSDT", levels=5)
    bids = [(100.0 - i, 1.0) for i in range(8)]
    asks = [(101.0 + i, 1.0) for i in range(8)]
    ok, rows = s.load_snapshot(1, bids, asks)
    assert ok and rows == []
    st, row = s.on_event(ev(1, 2, 0))                      # no change vs nothing emitted yet: first row
    assert st == "applied" and row is not None
    st, row = s.on_event(ev(3, 4, 2, bids=[(100.0, 1.0)]))   # same px/qty re-sent
    assert (st, row) == ("applied", None)
    st, row = s.on_event(ev(5, 6, 4, bids=[(93.0, 9.0)]))    # 8th level, outside the top 5
    assert (st, row) == ("applied", None)
    st, row = s.on_event(ev(7, 8, 6, asks=[(105.0, 4.0)]))   # 5th ask qty changes
    assert st == "applied" and row.columns["ask_qty_5"] == 4.0
    st, row = s.on_event(ev(9, 10, 8, bids=[(96.5, 1.0)]))   # a new level enters the top 5
    assert row is not None and row.columns["bid_px_5"] == 96.5
    st, _ = s.on_event(ev(20, 21, 15))                       # pu gap -> resync
    assert st == "gap"
    ok, rows = s.load_snapshot(30, bids, asks)
    assert ok and rows == []
    st, row = s.on_event(ev(29, 31, 30))                     # unchanged book, still emitted: first after resync
    assert st == "applied" and row is not None
