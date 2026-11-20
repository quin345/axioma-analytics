"""Binance futures websocket payloads -> rows for the bn_* tables.

A Row is (table, symbols, columns, at_us): at_us is the designated timestamp in
microseconds. Exchange timestamps arrive in ms, local receive time is passed in as
recv_ns (time.time_ns() taken before the JSON parse).
"""
import json
from collections import namedtuple

Row = namedtuple("Row", "table symbols columns at_us")

# Parsed: kind is "bookTicker" | "aggTrade" | "markPrice" | "depth" | None (unknown).
Parsed = namedtuple("Parsed", "kind symbol rows depth")

DepthEvent = namedtuple("DepthEvent", "symbol T E U u pu bids asks recv_us")


def _us(ms):
    return int(ms) * 1000


def _levels(raw):
    return [(float(p), float(q)) for p, q in raw]


def parse_message(raw, recv_ns):
    msg = json.loads(raw)
    d = msg.get("data", msg) if isinstance(msg, dict) else None
    if not isinstance(d, dict):
        return Parsed(None, None, [], None)
    e = d.get("e")
    recv_us = recv_ns // 1000
    sym = d.get("s")
    if e == "bookTicker":
        E = d.get("E", d.get("T"))
        T = d.get("T", E)
        row = Row("bn_book_ticker", {"symbol": sym}, {
            "event_ts": _us(E), "recv_ts": recv_us, "update_id": int(d["u"]),
            "bid_px": float(d["b"]), "bid_qty": float(d["B"]),
            "ask_px": float(d["a"]), "ask_qty": float(d["A"])}, _us(T))
        return Parsed("bookTicker", sym, [row], None)
    if e == "aggTrade":
        row = Row("bn_agg_trade", {"symbol": sym}, {
            "event_ts": _us(d["E"]), "recv_ts": recv_us, "agg_id": int(d["a"]),
            "price": float(d["p"]), "qty": float(d["q"]),
            "first_trade_id": int(d["f"]), "last_trade_id": int(d["l"]),
            "is_buyer_maker": bool(d["m"])}, _us(d["T"]))
        return Parsed("aggTrade", sym, [row], None)
    if e == "markPriceUpdate":
        row = Row("bn_mark_price", {"symbol": sym}, {
            "recv_ts": recv_us, "mark_px": float(d["p"]), "index_px": float(d["i"]),
            "est_settle_px": float(d["P"]), "funding_rate": float(d["r"]),
            "next_funding_ts": _us(d["T"])}, _us(d["E"]))
        return Parsed("markPrice", sym, [row], None)
    if e == "depthUpdate":
        ev = DepthEvent(sym, int(d["T"]), int(d["E"]), int(d["U"]), int(d["u"]), int(d["pu"]),
                        _levels(d["b"]), _levels(d["a"]), recv_us)
        return Parsed("depth", sym, depth_update_rows(ev), ev)
    return Parsed(None, sym, [], None)


def depth_update_rows(ev):
    rows = []
    for side, levels in (("bid", ev.bids), ("ask", ev.asks)):
        for px, qty in levels:
            rows.append(Row("bn_depth_update", {"symbol": ev.symbol, "side": side}, {
                "event_ts": _us(ev.E), "recv_ts": ev.recv_us, "first_update_id": ev.U,
                "final_update_id": ev.u, "prev_final_update_id": ev.pu,
                "price": px, "qty": qty}, _us(ev.T)))
    return rows


def snapshot_rows(symbol, snap, recv_us):
    """REST /fapi/v1/depth response -> bn_depth_snapshot rows (level 1 = best)."""
    ts = _us(snap.get("T") or snap.get("E") or recv_us // 1000)
    rows = []
    for side, key, rev in (("bid", "bids", True), ("ask", "asks", False)):
        lv = sorted(_levels(snap[key]), key=lambda x: x[0], reverse=rev)
        for i, (px, qty) in enumerate(lv, 1):
            rows.append(Row("bn_depth_snapshot", {"symbol": symbol, "side": side}, {
                "recv_ts": recv_us, "snapshot_id": int(snap["lastUpdateId"]),
                "level": i, "price": px, "qty": qty}, ts))
    return rows
