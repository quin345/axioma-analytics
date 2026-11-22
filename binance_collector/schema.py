"""DDL for the bn_* tables (the contract is documented in SCHEMA.md)."""

MAX_LEVELS = 5        # bn_book_l5 and bn_depth_snapshot keep the top 5 levels per side


# HOUR partitions + 47 h TTL for every table (docs/DATA_PLATFORM.md section 3.3, P9 / D8): QuestDB keeps at most 48 h.
# This package cannot import dataplane: TTL_HOURS mirrors dataplane.p9.TTL_H (the source of truth,
# QDB_RETENTION_HOURS - 1); dataplane/tests/test_p9.py fails if they differ.
TTL_HOURS = 47
PARTITION = f"HOUR TTL {TTL_HOURS} HOURS"


def _tbl(name, cols, keys, partition=PARTITION):
    body = ", ".join(f"{c} {t}" for c, t in cols)
    return (f"CREATE TABLE IF NOT EXISTS {name} ({body}) TIMESTAMP(ts) PARTITION BY {partition} WAL"
            + (f" DEDUP UPSERT KEYS({', '.join(keys)})" if keys else ""))


def _l5_cols():
    cols = [("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"),
            ("symbol", "SYMBOL"), ("final_update_id", "LONG")]
    for side in ("bid", "ask"):
        for kind in ("px", "qty"):
            cols += [(f"{side}_{kind}_{i}", "DOUBLE") for i in range(1, MAX_LEVELS + 1)]
    cols += [("bid_qty_sum_5", "DOUBLE"), ("ask_qty_sum_5", "DOUBLE"),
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
    "bn_depth_snapshot": _tbl("bn_depth_snapshot", [
        ("ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"),
        ("snapshot_id", "LONG"), ("side", "SYMBOL"), ("level", "INT"), ("price", "DOUBLE"),
        ("qty", "DOUBLE")], ["ts", "symbol", "snapshot_id", "side", "level"]),
    # HOUR partitions + 47 h TTL (docs/DATA_PLATFORM.md section 3.3): QuestDB keeps at most 48 h
    "bn_book_l5": _tbl("bn_book_l5", _l5_cols(), ["ts", "symbol", "final_update_id"],
                       partition=PARTITION),
    "bn_mark_price": _tbl("bn_mark_price", [
        ("ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"),
        ("mark_px", "DOUBLE"), ("index_px", "DOUBLE"), ("est_settle_px", "DOUBLE"),
        ("funding_rate", "DOUBLE"), ("next_funding_ts", "TIMESTAMP")], ["ts", "symbol"]),
    "bn_collector_event": _tbl("bn_collector_event", [
        ("ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("kind", "SYMBOL"), ("detail", "STRING")], None),
}

# bn_collector_event has no dedup today. The bus delivers at least once, so its writer-side copy
# (qdb-writer, P3) is created with these keys: a redelivered event then cannot duplicate.
EVENT_DEDUP_KEYS = ("ts", "symbol", "kind")


def ddl_for(name, physical=None, dedup_events=False):
    """DDL of table `name` under another physical name (shadow tables bn_*_v2, scratch tables).

    Identical to TABLES[name] except the name; with dedup_events the keyless bn_collector_event
    gets DEDUP UPSERT KEYS(EVENT_DEDUP_KEYS).
    """
    ddl = TABLES[name]
    physical = physical or name
    head = f"CREATE TABLE IF NOT EXISTS {name} ("
    assert ddl.startswith(head)
    ddl = f"CREATE TABLE IF NOT EXISTS {physical} (" + ddl[len(head):]
    if dedup_events and name == "bn_collector_event":
        ddl += f" DEDUP UPSERT KEYS({', '.join(EVENT_DEDUP_KEYS)})"
    return ddl


# Columns written as ILP timestamps ("<micros>t") rather than longs.
TS_COLUMNS = frozenset({"event_ts", "recv_ts", "next_funding_ts"})
