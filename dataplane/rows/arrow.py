"""Rows -> Arrow tables for the Fabric shipper (market.* / ops.* layout of section 3.2 / 4).

Built from the same Row objects as the QuestDB writer, so both sinks see identical values.
Time columns are datetime2(6) UTC (pa.timestamp("us")): ts, ts_event, ts_recv. ts_ingest is
filled by the database default. `pk` is the natural primary key of the Fabric table
(IGNORE_DUP_KEY or stage + anti-join makes replays idempotent, section 3.2).
"""
from collections import namedtuple

import pyarrow as pa

TS = pa.timestamp("us")
F8, I8, I4, BOOL, STR = pa.float64(), pa.int64(), pa.int32(), pa.bool_(), pa.string()

Spec = namedtuple("Spec", "fabric_table columns pk")

# QuestDB column name -> Fabric column name
_RENAME = {"event_ts": "ts_event", "recv_ts": "ts_recv"}

def _l5_columns():
    cols = [("ts", TS), ("ts_event", TS), ("ts_recv", TS), ("symbol", STR), ("final_update_id", I8)]
    for side in ("bid", "ask"):
        for kind in ("px", "qty"):
            cols += [(f"{side}_{kind}_{i}", F8) for i in range(1, 6)]
    return cols + [("bid_qty_sum_5", F8), ("ask_qty_sum_5", F8), ("mid", F8), ("microprice", F8)]


def _l2_columns():
    cols = [("ts", TS), ("ts_event", TS), ("ts_recv", TS), ("symbol", STR), ("final_update_id", I8)]
    for side in ("bid", "ask"):
        for kind in ("px", "qty"):
            cols += [(f"{side}_{kind}_{i}", F8) for i in range(1, 11)]
    return cols + [("bid_qty_sum_10", F8), ("ask_qty_sum_10", F8), ("mid", F8), ("microprice", F8)]


# The ct_depth PK includes ts (as its QuestDB DEDUP keys do): agg_dom history before the 2026-11-20 collector
# fix reused eventSeq after every restart (acgmarkets 136, icmarkets 114), so (account, symbol_id, event_seq)
# alone would make IGNORE_DUP_KEY drop real events. Since the fix eventSeq starts at wall-clock us, unique.
SPECS = {
    "bn_book_ticker": Spec("market.bn_book_ticker", [
        ("ts", TS), ("ts_event", TS), ("ts_recv", TS), ("symbol", STR), ("update_id", I8),
        ("bid_px", F8), ("bid_qty", F8), ("ask_px", F8), ("ask_qty", F8)],
        ("symbol", "update_id")),
    "bn_agg_trade": Spec("market.bn_agg_trade", [
        ("ts", TS), ("ts_event", TS), ("ts_recv", TS), ("symbol", STR), ("agg_id", I8),
        ("price", F8), ("qty", F8), ("first_trade_id", I8), ("last_trade_id", I8),
        ("is_buyer_maker", BOOL)], ("symbol", "agg_id")),
    "bn_depth_snapshot": Spec("market.bn_depth_snapshot", [
        ("ts", TS), ("ts_recv", TS), ("symbol", STR), ("snapshot_id", I8), ("side", STR),
        ("level", I4), ("price", F8), ("qty", F8)], ("symbol", "snapshot_id", "side", "level")),
    "bn_book_l5": Spec("market.bn_book_l5", _l5_columns(), ("symbol", "final_update_id")),
    # retired types (rows/legacy.py), shipped from the stream's retained messages only; PKs as in the P1 dump
    "bn_depth_update": Spec("market.bn_depth_update", [
        ("ts", TS), ("ts_event", TS), ("ts_recv", TS), ("symbol", STR), ("first_update_id", I8),
        ("final_update_id", I8), ("prev_final_update_id", I8), ("side", STR), ("price", F8), ("qty", F8)],
        ("ts", "symbol", "final_update_id", "side", "price")),
    "bn_book_l2": Spec("market.bn_book_l2", _l2_columns(), ("ts", "symbol", "final_update_id")),
    "bn_mark_price": Spec("market.bn_mark_price", [
        ("ts", TS), ("ts_recv", TS), ("symbol", STR), ("mark_px", F8), ("index_px", F8),
        ("est_settle_px", F8), ("funding_rate", F8), ("next_funding_ts", TS)],
        ("symbol", "ts")),
    "bn_collector_event": Spec("ops.collector_event", [
        ("ts", TS), ("symbol", STR), ("kind", STR), ("detail", STR)], ("ts", "symbol", "kind")),
    "ct_depth": Spec("market.ct_depth", [
        ("ts", TS), ("ts_recv", TS), ("account", STR), ("symbol_id", STR), ("broker", STR),
        ("event_seq", I8), ("total_bid", F8), ("total_ask", F8), ("best_bid", F8),
        ("best_ask", F8), ("imbalance", F8), ("imbalance_ratio", F8), ("vwap_bid", F8),
        ("vwap_ask", F8), ("vwap_spread", F8), ("rel_spread", F8), ("rel_vwap_spread", F8),
        ("valid", BOOL), ("bids", STR), ("asks", STR)], ("account", "symbol_id", "ts", "event_seq")),
    "ct_spot": Spec("market.ct_spot", [
        ("ts", TS), ("ts_recv", TS), ("account", STR), ("symbol_id", STR), ("broker", STR),
        ("seq", I8), ("bid", F8), ("ask", F8)], ("account", "symbol_id", "ts", "seq")),
}


def schema(table):
    return pa.schema(SPECS[table].columns)


def to_arrow(table, rows):
    """[Row] of one logical QuestDB table -> pa.Table in the Fabric column layout."""
    spec = SPECS[table]
    cols = {name: [] for name, _ in spec.columns}
    for r in rows:
        flat = {"ts": r.at_us}
        flat.update(r.symbols)
        for k, v in r.columns.items():
            flat[_RENAME.get(k, k)] = v
        for name in cols:
            cols[name].append(flat.get(name))
    return pa.table({name: pa.array(cols[name], type=typ) for name, typ in spec.columns})


def group_by_table(rows, names=None):
    """[Row] -> {logical table: [Row]} (reverse-maps physical names when `names` is given)."""
    rev = {v: k for k, v in (names or {}).items()}
    out = {}
    for r in rows:
        out.setdefault(rev.get(r.table, r.table), []).append(r)
    return out
