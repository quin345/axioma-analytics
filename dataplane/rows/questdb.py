"""Envelope -> QuestDB rows (pure). Same tables and columns as today's bn_* writer, plus the new
ct_depth / ct_spot layouts of section 4 and ops_collector_event.

`names` maps a logical table to the physical one, e.g. {"bn_book_ticker": "bn_book_ticker_v2"}
for the P3 shadow tables.
"""
import json

from .ilp import Row


# QuestDB DEDUP UPSERT KEYS per logical table (designated timestamp "ts" first). Sinks must be
# idempotent under these keys: replaying a message must not change the table.
KEYS = {
    "bn_book_ticker": ("ts", "symbol", "update_id"),
    "bn_agg_trade": ("ts", "symbol", "agg_id"),
    "bn_depth_update": ("ts", "symbol", "final_update_id", "side", "price"),
    "bn_depth_snapshot": ("ts", "symbol", "snapshot_id", "side", "level"),
    "bn_book_l2": ("ts", "symbol", "final_update_id"),
    "bn_mark_price": ("ts", "symbol"),
    "bn_collector_event": (),   # no dedup today (section 3.3: ops_collector_event keys ts, symbol, kind)
    "ct_depth": ("ts", "account", "symbol_id", "event_seq"),
    "ct_spot": ("ts", "account", "symbol_id", "seq"),
}

# DDL for the new tables (not executed in P2). PARTITION BY HOUR + TTL per section 3.3 / D8.
DDL = {
    "ct_depth": (
        "CREATE TABLE IF NOT EXISTS ct_depth (ts TIMESTAMP, ts_recv TIMESTAMP, account SYMBOL, "
        "symbol_id SYMBOL, broker SYMBOL, event_seq LONG, total_bid DOUBLE, total_ask DOUBLE, "
        "best_bid DOUBLE, best_ask DOUBLE, imbalance DOUBLE, imbalance_ratio DOUBLE, "
        "vwap_bid DOUBLE, vwap_ask DOUBLE, vwap_spread DOUBLE, rel_spread DOUBLE, "
        "rel_vwap_spread DOUBLE, valid BOOLEAN, bids VARCHAR, asks VARCHAR) "
        "TIMESTAMP(ts) PARTITION BY HOUR TTL 23 HOURS WAL "
        "DEDUP UPSERT KEYS(ts, account, symbol_id, event_seq)"),
    "ct_spot": (
        "CREATE TABLE IF NOT EXISTS ct_spot (ts TIMESTAMP, ts_recv TIMESTAMP, account SYMBOL, "
        "symbol_id SYMBOL, broker SYMBOL, seq LONG, bid DOUBLE, ask DOUBLE) "
        "TIMESTAMP(ts) PARTITION BY HOUR TTL 23 HOURS WAL "
        "DEDUP UPSERT KEYS(ts, account, symbol_id, seq)"),
}

_AGG_FLOATS = ("total_bid", "total_ask", "best_bid", "best_ask", "imbalance", "imbalance_ratio",
               "vwap_bid", "vwap_ask", "vwap_spread", "rel_spread", "rel_vwap_spread")


def _t(names, table):
    return names.get(table, table) if names else table


def _json(levels):
    return json.dumps(levels, separators=(",", ":"))


def supported(type_):
    """True if the type has a QuestDB layout (the qdb-writer skips the others)."""
    return type_ in _BUILDERS


def qdb_rows(env, names=None):
    """Envelope -> [Row]. Raises KeyError for a type without a QuestDB layout."""
    return _BUILDERS[env.type](env, names)


def _book_ticker(env, names):
    p = env.payload
    return [Row(_t(names, "bn_book_ticker"), {"symbol": p["symbol"]}, {
        "event_ts": env.ts_event, "recv_ts": env.ts_recv, "update_id": p["update_id"],
        "bid_px": p["bid_px"], "bid_qty": p["bid_qty"], "ask_px": p["ask_px"],
        "ask_qty": p["ask_qty"]}, env.ts_exch)]


def _agg_trade(env, names):
    p = env.payload
    return [Row(_t(names, "bn_agg_trade"), {"symbol": p["symbol"]}, {
        "event_ts": env.ts_event, "recv_ts": env.ts_recv, "agg_id": p["agg_id"],
        "price": p["price"], "qty": p["qty"], "first_trade_id": p["first_trade_id"],
        "last_trade_id": p["last_trade_id"], "is_buyer_maker": p["is_buyer_maker"]}, env.ts_exch)]


def _mark_price(env, names):
    p = env.payload
    return [Row(_t(names, "bn_mark_price"), {"symbol": p["symbol"]}, {
        "recv_ts": env.ts_recv, "mark_px": p["mark_px"], "index_px": p["index_px"],
        "est_settle_px": p["est_settle_px"], "funding_rate": p["funding_rate"],
        "next_funding_ts": p["next_funding_ts"]}, env.ts_exch)]


def _depth_update(env, names):
    p = env.payload
    table = _t(names, "bn_depth_update")
    rows = []
    for side, levels in (("bid", p["bids"]), ("ask", p["asks"])):
        for px, qty in levels:
            rows.append(Row(table, {"symbol": p["symbol"], "side": side}, {
                "event_ts": env.ts_event, "recv_ts": env.ts_recv,
                "first_update_id": p["first_update_id"], "final_update_id": p["final_update_id"],
                "prev_final_update_id": p["prev_final_update_id"], "price": px, "qty": qty},
                env.ts_exch))
    return rows


def _depth_snapshot(env, names):
    p = env.payload
    table = _t(names, "bn_depth_snapshot")
    rows = []
    for side, levels in (("bid", p["bids"]), ("ask", p["asks"])):
        for i, (px, qty) in enumerate(levels, 1):
            rows.append(Row(table, {"symbol": p["symbol"], "side": side}, {
                "recv_ts": env.ts_recv, "snapshot_id": p["snapshot_id"], "level": i,
                "price": px, "qty": qty}, env.ts_exch))
    return rows


def _book_l2(env, names):
    p = env.payload
    cols = {"event_ts": env.ts_event, "recv_ts": env.ts_recv, "final_update_id": p["final_update_id"]}
    for side, levels in (("bid", p["bids"]), ("ask", p["asks"])):
        for i, (px, qty) in enumerate(levels, 1):
            cols[f"{side}_px_{i}"] = px
            cols[f"{side}_qty_{i}"] = qty
    cols["bid_qty_sum_10"] = p["bid_qty_sum_10"]
    cols["ask_qty_sum_10"] = p["ask_qty_sum_10"]
    for k in ("mid", "microprice"):
        if k in p:
            cols[k] = p[k]
    return [Row(_t(names, "bn_book_l2"), {"symbol": p["symbol"]}, cols, env.ts_exch)]


def _collector_event(env, names):
    p = env.payload
    return [Row(_t(names, "bn_collector_event"), {"symbol": p["symbol"], "kind": p["kind"]},
                {"detail": p["detail"]}, env.ts_recv)]


def _ct_depth(env, names):
    p = env.payload
    cols = {"ts_recv": env.ts_recv, "event_seq": p["eventSeq"]}
    cols.update({k: p[k] for k in _AGG_FLOATS})
    cols.update(valid=p["valid"], bids=_json(p["bids"]), asks=_json(p["asks"]))
    return [Row(_t(names, "ct_depth"), {
        "account": p["ctidTraderAccountId"], "symbol_id": p["symbolId"], "broker": p["broker"]},
        cols, env.ts_exch)]


def _ct_spot(env, names):
    p = env.payload
    return [Row(_t(names, "ct_spot"), {
        "account": p["account"], "symbol_id": p["symbol_id"], "broker": p["broker"]},
        {"ts_recv": env.ts_recv, "seq": p["seq"], "bid": p["bid"], "ask": p["ask"]}, env.ts_exch)]


_BUILDERS = {
    "binance.book_ticker": _book_ticker, "binance.agg_trade": _agg_trade,
    "binance.mark_price": _mark_price, "binance.depth_update": _depth_update,
    "binance.depth_snapshot": _depth_snapshot, "binance.book_l2": _book_l2,
    "binance.collector_event": _collector_event,
    "ctrader.depth": _ct_depth, "ctrader.spot": _ct_spot,
}


def row_key(row, logical_table=None):
    """Natural dedup key of a Row (matches the QuestDB UPSERT KEYS). Tables without keys
    (collector events) key on everything, i.e. (table, ts, symbols, columns)."""
    table = logical_table or row.table
    names = KEYS.get(table)
    if not names:
        return (table, row.at_us, tuple(sorted(row.symbols.items())),
                tuple(sorted(row.columns.items())))
    flat = {**row.symbols, **row.columns, "ts": row.at_us}
    return (table,) + tuple(flat[n] for n in names)
