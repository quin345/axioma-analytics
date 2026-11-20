"""DDL for the bn_* tables (the contract is documented in SCHEMA.md)."""

MAX_LEVELS = 10


def _tbl(name, cols, keys):
    body = ", ".join(f"{c} {t}" for c, t in cols)
    return (f"CREATE TABLE IF NOT EXISTS {name} ({body}) TIMESTAMP(ts) PARTITION BY DAY WAL"
            + (f" DEDUP UPSERT KEYS({', '.join(keys)})" if keys else ""))


def _l2_cols():
    cols = [("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"),
            ("symbol", "SYMBOL"), ("final_update_id", "LONG")]
    for side in ("bid", "ask"):
        for kind in ("px", "qty"):
            cols += [(f"{side}_{kind}_{i}", "DOUBLE") for i in range(1, MAX_LEVELS + 1)]
    cols += [("bid_qty_sum_10", "DOUBLE"), ("ask_qty_sum_10", "DOUBLE"),
             ("mid", "DOUBLE"), ("microprice", "DOUBLE")]
    return cols


TABLES = {
    "bn_book_ticker": _tbl("bn_book_ticker", [
        ("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"),
        ("symbol", "SYMBOL"), ("update_id", "LONG"), ("bid_px", "DOUBLE"), ("bid_qty", "DOUBLE"),
        ("ask_px", "DOUBLE"), ("ask_qty", "DOUBLE")], ["ts", "symbol", "update_id"]),
    "bn_agg_trade": _tbl("bn_agg_trade", [
        ("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"),
        ("symbol", "SYMBOL"), ("agg_id", "LONG"), ("price", "DOUBLE"), ("qty", "DOUBLE"),
        ("first_trade_id", "LONG"), ("last_trade_id", "LONG"), ("is_buyer_maker", "BOOLEAN")],
        ["ts", "symbol", "agg_id"]),
    "bn_depth_update": _tbl("bn_depth_update", [
        ("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"),
        ("symbol", "SYMBOL"), ("first_update_id", "LONG"), ("final_update_id", "LONG"),
        ("prev_final_update_id", "LONG"), ("side", "SYMBOL"), ("price", "DOUBLE"),
        ("qty", "DOUBLE")], ["ts", "symbol", "final_update_id", "side", "price"]),
    "bn_depth_snapshot": _tbl("bn_depth_snapshot", [
        ("ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"),
        ("snapshot_id", "LONG"), ("side", "SYMBOL"), ("level", "INT"), ("price", "DOUBLE"),
        ("qty", "DOUBLE")], ["ts", "symbol", "snapshot_id", "side", "level"]),
    "bn_book_l2": _tbl("bn_book_l2", _l2_cols(), ["ts", "symbol", "final_update_id"]),
    "bn_mark_price": _tbl("bn_mark_price", [
        ("ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"),
        ("mark_px", "DOUBLE"), ("index_px", "DOUBLE"), ("est_settle_px", "DOUBLE"),
        ("funding_rate", "DOUBLE"), ("next_funding_ts", "TIMESTAMP")], ["ts", "symbol"]),
    "bn_collector_event": _tbl("bn_collector_event", [
        ("ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("kind", "SYMBOL"), ("detail", "STRING")], None),
}

# Columns written as ILP timestamps ("<micros>t") rather than longs.
TS_COLUMNS = frozenset({"event_ts", "recv_ts", "next_funding_ts"})
