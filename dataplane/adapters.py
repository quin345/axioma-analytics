"""Source messages -> (type, key, payload, clocks). Pure functions, no I/O.

Binance: the raw websocket message (same input as binance_collector.parse.parse_message) and
the REST snapshot. cTrader: the aggregate dict the collector sends to Event Hub today.
Payloads carry everything needed to rebuild today's QuestDB rows (rows/questdb.py).
"""
import json
from collections import namedtuple
from datetime import datetime, timezone

# ts_exch / ts_event in microseconds or None; ts_exch_src only set for cTrader depth.
Event = namedtuple("Event", "type key payload ts_exch ts_event ts_exch_src", defaults=(None,))


SNAPSHOT_LEVELS = 5      # = binance_collector.parse.SNAPSHOT_LEVELS


def _us(ms):
    return int(ms) * 1000


def _levels(raw):
    return [[float(p), float(q)] for p, q in raw]


def binance_from_ws(raw, recv_ns):
    """One combined-stream websocket message -> [Event] (empty for unknown/ignored kinds).

    recv_ns is time.time_ns() taken before the JSON parse; it becomes the envelope ts_recv
    (pass recv_ns // 1000 to the publisher).
    """
    msg = json.loads(raw)
    d = msg.get("data", msg) if isinstance(msg, dict) else None
    if not isinstance(d, dict):
        return []
    e = d.get("e")
    sym = d.get("s")
    if e == "bookTicker":
        E = d.get("E", d.get("T"))
        T = d.get("T", E)
        return [Event("binance.book_ticker", f"{sym}:{int(d['u'])}", {
            "symbol": sym, "update_id": int(d["u"]), "bid_px": float(d["b"]), "bid_qty": float(d["B"]),
            "ask_px": float(d["a"]), "ask_qty": float(d["A"])}, _us(T), _us(E))]
    if e == "aggTrade":
        return [Event("binance.agg_trade", f"{sym}:{int(d['a'])}", {
            "symbol": sym, "agg_id": int(d["a"]), "price": float(d["p"]), "qty": float(d["q"]),
            "first_trade_id": int(d["f"]), "last_trade_id": int(d["l"]),
            "is_buyer_maker": bool(d["m"])}, _us(d["T"]), _us(d["E"]))]
    if e == "markPriceUpdate":
        return [Event("binance.mark_price", f"{sym}:{int(d['E'])}", {
            "symbol": sym, "mark_px": float(d["p"]), "index_px": float(d["i"]),
            "est_settle_px": float(d["P"]), "funding_rate": float(d["r"]),
            "next_funding_ts": _us(d["T"])}, _us(d["E"]), _us(d["E"]))]
    # depthUpdate is deliberately not published (no binance.depth_update since 2026-11-21): the
    # collector uses the diffs only to maintain its local book (-> binance.book_l5).
    return []


def binance_snapshot(symbol, snap, recv_us):
    """REST /fapi/v1/depth response -> Event. Levels are sorted best first; only the top 5 per side
    are kept (the full snapshot is used in memory by the collector for sync)."""
    ts = _us(snap.get("T") or snap.get("E") or recv_us // 1000)
    sid = int(snap["lastUpdateId"])
    bids = sorted(_levels(snap["bids"]), key=lambda x: x[0], reverse=True)[:SNAPSHOT_LEVELS]
    asks = sorted(_levels(snap["asks"]), key=lambda x: x[0])[:SNAPSHOT_LEVELS]
    return Event("binance.depth_snapshot", f"{symbol}:{sid}:{recv_us}",
                 {"symbol": symbol, "snapshot_id": sid, "bids": bids, "asks": asks}, ts, None)


def binance_book_l5(row):
    """The collector's derived top-5 row (binance_collector.book.BookSync.l5_row, table bn_book_l5) -> Event.

    Duck-typed on the row (.symbols, .columns, .at_us) so dataplane does not import the collector.
    ts_exch = T (the row's designated ts), ts_event = E; the caller passes row.columns['recv_ts']
    as ts_recv. Levels are best first; mid and microprice are absent when a side is empty.
    """
    c = row.columns
    sym = row.symbols["symbol"]
    bids, asks = [], []
    for side, out in (("bid", bids), ("ask", asks)):
        i = 1
        while f"{side}_px_{i}" in c:
            out.append([c[f"{side}_px_{i}"], c[f"{side}_qty_{i}"]])
            i += 1
    payload = {"symbol": sym, "final_update_id": int(c["final_update_id"]), "bids": bids, "asks": asks,
               "bid_qty_sum_5": c["bid_qty_sum_5"], "ask_qty_sum_5": c["ask_qty_sum_5"]}
    for k in ("mid", "microprice"):
        if k in c:
            payload[k] = c[k]
    return Event("binance.book_l5", f"{sym}:{payload['final_update_id']}", payload,
                 row.at_us, c["event_ts"])


def binance_extra_from_ws(raw):
    """forceOrder / tradingSession websocket message -> [Event] (empty for anything else).

    Reference of the bn-collector (Rust) payloads; binance_from_ws (the Python rollback collector)
    deliberately does not handle these kinds.
    forceOrder: ts_exch = o.T (trade time), ts_event = E, key <SYMBOL>:<T>:<E>.
    tradingSession: market = e verbatim (EquityUpdate, CommodityUpdate, FXUpdate, KR_/HK_/CN_/TW_EquityUpdate),
    start_ts / end_ts = t / T in us, ts_exch = ts_event = E, key <MARKET>:<E>.
    """
    msg = json.loads(raw)
    d = msg.get("data", msg) if isinstance(msg, dict) else None
    if not isinstance(d, dict):
        return []
    e = d.get("e")
    if e == "forceOrder":
        o = d["o"]
        sym, t, ev = o["s"], int(o["T"]), int(d["E"])
        return [Event("binance.forceorder", f"{sym}:{t}:{ev}", {
            "symbol": sym, "side": o["S"], "order_type": o["o"], "tif": o["f"], "qty": float(o["q"]),
            "price": float(o["p"]), "avg_price": float(o["ap"]), "status": o["X"],
            "last_filled_qty": float(o["l"]), "filled_qty": float(o["z"])}, _us(t), _us(ev))]
    if isinstance(e, str) and e.endswith("Update") and "s" not in d and "S" in d and "t" in d:
        ev = int(d["E"])
        return [Event("binance.trading_session", f"{e}:{ev}", {
            "market": e, "session_type": d["S"], "start_ts": _us(d["t"]), "end_ts": _us(d["T"])},
            _us(ev), _us(ev))]
    return []


def binance_book_l20(symbol, final_update_id, bids, asks, t_ms, e_ms):
    """The collector's top-N row (BOOK_LEVELS_STORED 6..20, table bn_book_l20) -> Event. Levels best first;
    ts_exch = T, ts_event = E of the depth diff, key <SYMBOL>:<final_update_id>."""
    fid = int(final_update_id)
    return Event("binance.book_l20", f"{symbol}:{fid}", {
        "symbol": symbol, "final_update_id": fid, "bids": [[float(p), float(q)] for p, q in bids],
        "asks": [[float(p), float(q)] for p, q in asks]}, _us(t_ms), _us(e_ms))


def binance_collector_event(symbol, kind, detail, recv_us):
    return Event("binance.collector_event", f"{symbol}:{kind}:{recv_us}",
                 {"symbol": symbol, "kind": kind, "detail": detail}, None, None)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _iso_to_us(iso):
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int((dt - _EPOCH).total_seconds()) * 1_000_000 + dt.microsecond


def ctrader_depth(row, timestamp_ms=None):
    """The dict main.on_depth sends to the sink (aggregate fields + bids + asks) -> Event.

    The payload is that body verbatim: same keys in the same order, same value types. The levels
    become [price, size] lists, which is what json.dumps makes of the collector's tuples, and their
    numbers are NOT converted (the collector sends cTrader's raw integers, x 1e5 for prices; a float
    would serialise as "353362000.0" and land in agg_dom as a real instead of a long). That is what
    lets the es-forwarder re-send byte-identical Event Hub JSON (json.dumps(payload)). Pass
    timestamp_ms (the collector has it) for an exact ts_exch; otherwise it is parsed from
    row['timestamp'].
    """
    ts_exch = _us(timestamp_ms) if timestamp_ms is not None else _iso_to_us(row["timestamp"])
    payload = dict(row)
    payload["bids"] = [[p, s] for p, s in row["bids"]]
    payload["asks"] = [[p, s] for p, s in row["asks"]]
    return Event("ctrader.depth", row["eventId"], payload, ts_exch, None, "last_spot")


def ctrader_spot(broker, account, symbol_id, seq, timestamp_ms, bid, ask):
    key = f"{account}-{symbol_id}-{int(timestamp_ms)}-{seq}"
    return Event("ctrader.spot", key, {
        "broker": broker, "account": str(account), "symbol_id": str(symbol_id), "seq": int(seq),
        "bid": None if bid is None else float(bid), "ask": None if ask is None else float(ask)},
        _us(timestamp_ms), None)
