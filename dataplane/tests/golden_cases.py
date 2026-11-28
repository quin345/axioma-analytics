"""Inputs for the golden envelope samples (tests/golden/<type>.v1.json).

Binance inputs are raw websocket / REST messages as the collector receives them; the cTrader
depth input is the dict collector/main.py:on_depth sends to the sink, as produced by
collector/aggregate.py:build_aggregate (+ bids/asks); the values were generated with that
function (symbol 136, seq 5021, timestamp_ms 1795168801234). Regenerate the files with
`GOLDEN_UPDATE=1 pytest dataplane/tests/test_golden.py` after an intentional change.
"""
import json

from .. import adapters
from ..envelope import Envelope

RECV_NS = 1_795_184_745_700_123_456
RECV_US = RECV_NS // 1000
SRC, RUN = "binance-collector@XAUUSDT", "0123456789abcdef0123456789abcdef"


def wrap(stream, d):
    return json.dumps({"stream": stream, "data": d})


WS = {
    "binance.book_ticker": wrap("xauusdt@bookTicker", {
        "e": "bookTicker", "u": 12179792477312, "s": "XAUUSDT", "b": "3581.95", "B": "41.313",
        "a": "3581.96", "A": "32.413", "T": 1795184745636, "E": 1795184745637, "st": 1}),
    "binance.agg_trade": json.dumps({
        "e": "aggTrade", "E": 1795184783301, "a": 109841043, "s": "XAUUSDT", "p": "3578.52",
        "q": "0.838", "nq": "0.838", "f": 252111133, "l": 252111134, "T": 1795184783151, "m": True,
        "st": 1}),
    "binance.mark_price": wrap("xauusdt@markPrice@1s", {
        "e": "markPriceUpdate", "E": 1795184800000, "s": "XAUUSDT", "p": "3580.1", "P": "3577.6",
        "i": "3578.3", "r": "0.00002485", "T": 1795190400000}),
    "binance.depth_update": wrap("xauusdt@depth@100ms", {
        "e": "depthUpdate", "E": 1795184765099, "T": 1795184765097, "s": "XAUUSDT", "U": 10, "u": 15,
        "pu": 9, "b": [["3564.54", "0.000"], ["3564.50", "2"]], "a": [["3570", "1.5"]]}),
}
# bn-collector only (adapters.binance_extra_from_ws): the shapes of the live messages (2026-11-28), clocks
# moved next to RECV_US so validate(now=ts_recv) accepts them
WS_EXTRA = {
    "binance.forceorder": wrap("xauusdt@forceOrder", {
        "e": "forceOrder", "E": 1795184745690, "o": {
            "s": "XAUUSDT", "S": "SELL", "o": "LIMIT", "f": "IOC", "q": "0.050", "p": "3571.20",
            "ap": "3575.84", "X": "FILLED", "l": "0.050", "z": "0.050", "T": 1795184745682,
            "ps": "XAUUSDT", "st": 1}}),
    "binance.trading_session": wrap("tradingSession", {
        "e": "CommodityUpdate", "E": 1795184745650, "t": 1795132800000, "T": 1795219200000,
        "S": "REGULAR"}),
}
SNAPSHOT = {"lastUpdateId": 7, "T": 1795184745000, "bids": [["3581.9", "2"], ["3581.95", "4"]],
            "asks": [["3582.1", "1"], ["3582.0", "1.5"]]}

CT_ROW = {
    "eventId": "49208255-136-5021", "timestamp": "2026-11-20T10:00:01.234000+00:00", "eventSeq": 5021,
    "eventDate": "2026-11-20", "total_bid": 12.0, "total_ask": 9.0, "best_bid": 2630.15,
    "best_ask": 2630.45, "imbalance": 3.0, "imbalance_ratio": 0.14285714285714285,
    "vwap_bid": 2630.0625, "vwap_ask": 2630.5333333333333, "vwap_spread": 0.470833333333303,
    "rel_spread": 0.00011405543093933282, "rel_vwap_spread": 0.00017900366244660417,
    "broker": "acgmarkets", "ctidTraderAccountId": "49208255", "symbolId": "136", "valid": True,
    "bids": [(2630.15, 5.0), (2630.0, 7.0)], "asks": [(2630.45, 4.0), (2630.6, 5.0)]}
CT_TS_MS = 1795168801234


# Real path for the derived book_l5 message: the collector's BookSync replays the golden depth diff
# on top of this snapshot (lastUpdateId 12 lies inside the diff's U=10..u=15) and emits the top-5 row.
BOOK_SNAPSHOT = {"bids": [["3564.50", "1"], ["3564.40", "3"], ["3564.54", "5"]],
                 "asks": [["3570.00", "2"], ["3571.00", "4"]]}


def book_l5_row():
    from binance_collector.book import BookSync
    from binance_collector.parse import _levels, parse_message
    sync = BookSync("XAUUSDT", 5)
    sync.on_event(parse_message(WS["binance.depth_update"], RECV_NS).depth)
    ok, rows = sync.load_snapshot(12, _levels(BOOK_SNAPSHOT["bids"]), _levels(BOOK_SNAPSHOT["asks"]))
    assert ok and len(rows) == 1
    return rows[0]


def book_l20_row():
    """The top-N row (BOOK_LEVELS_STORED=20) of the same golden book path as book_l5_row."""
    from binance_collector.book import BookSync
    from binance_collector.parse import _levels, parse_message
    sync = BookSync("XAUUSDT", 20)
    sync.on_event(parse_message(WS["binance.depth_update"], RECV_NS).depth)
    ok, rows = sync.load_snapshot(12, _levels(BOOK_SNAPSHOT["bids"]), _levels(BOOK_SNAPSHOT["asks"]))
    assert ok and len(rows) == 1
    return rows[0]


def events():
    """name -> (Event, ts_recv_us, src)."""
    out = {}
    for name, raw in WS.items():
        if name == "binance.depth_update":     # no longer published (the diff only feeds the book)
            assert adapters.binance_from_ws(raw, RECV_NS) == []
            continue
        out[name] = (adapters.binance_from_ws(raw, RECV_NS)[0], RECV_US, SRC)
    out["binance.depth_snapshot"] = (adapters.binance_snapshot("XAUUSDT", SNAPSHOT, RECV_US), RECV_US, SRC)
    out["binance.book_l5"] = (adapters.binance_book_l5(book_l5_row()), RECV_US, SRC)
    for name, raw in WS_EXTRA.items():
        out[name] = (adapters.binance_extra_from_ws(raw)[0], RECV_US, SRC)
    l20 = adapters.binance_book_l5(book_l20_row())          # the generic levels reader, then the l20 payload
    out["binance.book_l20"] = (adapters.binance_book_l20(
        "XAUUSDT", l20.payload["final_update_id"], l20.payload["bids"], l20.payload["asks"],
        l20.ts_exch // 1000, l20.ts_event // 1000), RECV_US, SRC)
    out["binance.collector_event"] = (adapters.binance_collector_event(
        "XAUUSDT", "resync", "pu=9 != previous u=8", RECV_US), RECV_US, SRC)
    out["ctrader.depth"] = (adapters.ctrader_depth(CT_ROW, CT_TS_MS), RECV_US, "ctrader-collector@acgmarkets-136")
    out["ctrader.spot"] = (adapters.ctrader_spot("acgmarkets", 49208255, 136, 77, CT_TS_MS, 2630.15, 2630.45),
                           RECV_US, "ctrader-collector@acgmarkets-136")
    return out


def envelope(name, pseq=1):
    ev, recv_us, src = events()[name]
    return Envelope(type=ev.type, sv=1, key=ev.key, src=src, run=RUN, pseq=pseq, ts_exch=ev.ts_exch,
                    ts_event=ev.ts_event, ts_recv=recv_us, ts_pub=recv_us + 150, payload=ev.payload,
                    ts_exch_src=ev.ts_exch_src)
