"""Second sink of export_flat: the same rows into Fabric SQL `bars.metrics_<tf>` (DATA_PLATFORM.md P7d).

SQLite stays the webapp's store and is written first, unchanged. This sink is best effort: the caller logs a
failure and the export still succeeds. The Fabric tables are PK rowstore with IGNORE_DUP_KEY (duplicates are
silently dropped, never replaced), so an upsert is DELETE of the slot range then INSERT, in one transaction per
instrument. Re-running a slot therefore replaces its row, as `INSERT OR REPLACE` does in SQLite.
Columns are the intersection of the export's columns and the table's, so a table created from an older SQLite
layout still loads (missing columns are reported, not fatal).
"""
import db

SCHEMA = "bars"
KEY = ("ctid_trader_account", "symbol_id", "slot_end")


def _identifier(name):
    if not name.replace("_", "").isalnum():
        raise ValueError(f"bad identifier {name!r}")
    return name


def _table_columns(conn, table):
    cur = conn.cursor()
    try:
        cur.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?", (SCHEMA, table))
        return {r[0] for r in cur.fetchall()}
    finally:
        cur.close()


def upsert_rows(conn, rows, columns, table, computed_at, log=print):
    """Replace/insert `rows` (dicts keyed by `columns`) in bars.<table>. Returns the row count.

    `conn` is a DB-API connection (autocommit off is not assumed: each instrument runs inside explicit
    BEGIN/COMMIT statements so a failure leaves the table as it was).
    """
    if not rows:
        return 0
    table = _identifier(table)
    have = _table_columns(conn, table)
    if not have:
        raise RuntimeError(f"{SCHEMA}.{table} does not exist in Fabric (run tools.fabric_sink init)")
    cols = [c for c in list(columns) + ["computed_at"] if c in have]
    missing = [c for c in list(columns) if c not in have]
    if missing:
        log(f"fabric {SCHEMA}.{table}: columns not in the table, skipped: {', '.join(missing[:6])}"
            f"{' ...' if len(missing) > 6 else ''}")
    for k in KEY:
        if k not in cols:
            raise RuntimeError(f"{SCHEMA}.{table} lacks key column {k}")

    insert = (f"INSERT INTO {SCHEMA}.{table} ({', '.join(cols)}) "
              f"VALUES ({', '.join('?' for _ in cols)})")
    delete = (f"DELETE FROM {SCHEMA}.{table} WHERE ctid_trader_account = ? AND symbol_id = ? "
              "AND slot_end >= ? AND slot_end <= ?")
    per_instrument = {}
    for row in rows:
        per_instrument.setdefault((str(row["ctid_trader_account"]), str(row["symbol_id"])), []).append(row)

    written = 0
    cur = conn.cursor()
    try:
        for (account, symbol_id), group in per_instrument.items():
            stamps = [r["slot_end"] for r in group]
            payload = [[db._metric_value(dict(r, computed_at=computed_at).get(c)) for c in cols]
                       for r in group]
            cur.execute("BEGIN TRANSACTION")
            try:
                cur.execute(delete, (account, symbol_id, min(stamps), max(stamps)))
                cur.executemany(insert, payload)
                cur.execute("COMMIT")
            except Exception:
                cur.execute("IF @@TRANCOUNT > 0 ROLLBACK")
                raise
            written += len(group)
    finally:
        cur.close()
    return written


def write_rows(rows, columns, table, computed_at, connect=None, log=print):
    """Connect (fabric_sink policy: few retries) and upsert. Raises on failure; the caller decides to log."""
    if connect is None:
        import depth_source
        connect = depth_source._fabric_connect
    conn = connect()
    try:
        return upsert_rows(conn, rows, columns, table, computed_at, log=log)
    finally:
        try:
            conn.close()
        except Exception:                       # noqa: BLE001
            pass
