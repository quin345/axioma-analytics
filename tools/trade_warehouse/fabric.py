"""Fabric side of the warehouse (docs/DATA_PLATFORM.md P7a): the `trading.*` tables of the Fabric SQL database.

The tables are the ones the P1 dump created: `ts datetime2(6)`, `instance`, `timeframe`, `run_mode`, the
journal columns, and a clustered PRIMARY KEY (ts, instance, <natural key>) WITH (IGNORE_DUP_KEY = ON) - the same
keys as the QuestDB DEDUP UPSERT KEYS. Mutable journal tables (runs, signals, orders, bars) must be updated, which
IGNORE_DUP_KEY does not do, so `FabricStore.upsert` deletes the rows by their full key and bulk-inserts the new
versions; append-only tables go through the same path (idempotent either way).

`FabricStore` is the only class that talks SQL, so the sync logic (fabric_sync.py) is tested against an in-memory
store. Connection errors are retried only briefly (`QuickFabric`): a Fabric outage must not hold the cron lock
and delay the QuestDB sync that runs in the same job.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Optional

EPOCH = dt.datetime(1970, 1, 1)
SCHEMA = "trading"
CHUNK = 300                      # key tuples per DELETE (3 parameters each, well under the 2100 limit)
INT_TYPES = ("bigint", "int", "smallint", "tinyint")
FLOAT_TYPES = ("float", "real")
HWM_COL = {"id": "id", "ts": "ts"}
QUICK = dict(attempts=2, base=2.0, cap=10.0)


def ms_to_dt(ms: int) -> dt.datetime:
    return EPOCH + dt.timedelta(microseconds=int(ms) * 1000)


def dt_to_ms(t: dt.datetime) -> int:
    return int((t - EPOCH) / dt.timedelta(milliseconds=1))


def sql_type(decl: str) -> str:
    """SQLite declared type -> T-SQL type for a column added later (same mapping as sync.qtype)."""
    d = (decl or "").upper()
    if "INT" in d:
        return "bigint"
    if any(x in d for x in ("REAL", "FLOA", "DOUB")):
        return "float"
    return "varchar(256)"


def coerce(v, dtype: str):
    """A journal value for a Fabric column type; None when it cannot be represented (NaN, wrong type)."""
    if v is None:
        return None
    try:
        if dtype in INT_TYPES:
            if isinstance(v, float) and not math.isfinite(v):
                return None
            return int(v)
        if dtype in FLOAT_TYPES:
            f = float(v)
            return f if math.isfinite(f) else None
        if dtype == "bit":
            return bool(v)
        if dtype.startswith("datetime"):
            return v
        return str(v)
    except (TypeError, ValueError):
        return None


def quick_fabric(cfg, log=print):
    """A fabric_sink Fabric connection with a short retry budget (2 retries, <= 10 s backoff)."""
    from tools.fabric_sink.db import Fabric, retry

    class _Quick(Fabric):
        def connect(self):
            import mssql_python
            if self.conn is not None:
                try:
                    self.conn.close()
                except Exception:           # noqa: BLE001
                    pass
            self.conn = retry(lambda: mssql_python.connect(self.cfg.connection_string(), autocommit=True),
                              log=self.log, what="connect", **QUICK)
            return self.conn

        def _run(self, go, what):
            def wrapped():
                try:
                    return go()
                except Exception:
                    try:
                        self.conn.execute("SELECT 1")
                    except Exception:       # noqa: BLE001
                        self.connect()
                    raise
            return retry(wrapped, log=self.log, what=what, **QUICK)

    return _Quick(cfg, log)


class FabricStore:
    """trading.* access over a fabric_sink Fabric connection."""

    def __init__(self, fab, schema: str = SCHEMA, log=print):
        self.fab, self.schema, self.log = fab, schema, log
        self._cols: dict[str, dict] = {}

    def fq(self, table: str) -> str:
        from tools.fabric_sink.schema import qname
        return qname(self.schema, table)

    # -- schema ----------------------------------------------------------------------------------
    def columns(self, table: str, refresh: bool = False) -> dict:
        """{column: (data type, max length or None)} ({} when the table does not exist)."""
        if refresh or table not in self._cols:
            rows = self.fab.query("SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH FROM "
                                  "INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? "
                                  "ORDER BY ORDINAL_POSITION", (self.schema, table))
            self._cols[table] = {r[0]: (str(r[1]).lower(), r[2]) for r in rows}
        return self._cols[table]

    def create_table(self, table: str, jcols: dict, keys: tuple):
        """The dump's layout, for a table that does not exist yet. keys: journal key columns (renamed)."""
        from tools.fabric_sink.schema import Col, create_table_sql
        cols = [Col("ts", "TIMESTAMP", nullable=False), Col("instance", "SYMBOL", 32, nullable=False),
                Col("timeframe", "SYMBOL", 32), Col("run_mode", "SYMBOL", 32)]
        for c, decl in jcols.items():
            ty = sql_type(decl)
            cols.append(Col(c, "LONG" if ty == "bigint" else "DOUBLE" if ty == "float" else "STRING",
                            nullable=c not in keys))
        self.fab.execute(create_table_sql(self.schema, table, cols, ("ts", "instance", *keys)))
        self.columns(table, refresh=True)

    def add_columns(self, table: str, jcols: dict) -> list:
        """Journal columns that appeared after the dump: ALTER TABLE ADD (nullable)."""
        from tools.fabric_sink.schema import check_ident, qident
        have = self.columns(table)
        added = []
        for c, decl in jcols.items():
            if c not in have:
                self.fab.execute(f"ALTER TABLE {self.fq(table)} ADD {qident(check_ident(c))} {sql_type(decl)} NULL")
                added.append(c)
        if added:
            self.columns(table, refresh=True)
        return added

    def fit_text(self, table: str, rows: list, keys: tuple):
        """Widen (or switch to nvarchar) text columns that the new rows do not fit. Key columns cannot be altered."""
        from tools.fabric_sink.schema import qident
        have = self.columns(table)
        for c, (dtype, ln) in list(have.items()):
            if dtype not in ("varchar", "char") or c in keys:
                continue
            mx, uni = 0, False
            for r in rows:
                v = r.get(c)
                if v is None:
                    continue
                s = str(v)
                mx = max(mx, len(s))
                if not uni:
                    try:
                        s.encode("cp1252")
                    except UnicodeEncodeError:
                        uni = True
            if uni or (ln not in (None, -1) and mx > ln):
                new = "nvarchar" if uni else "varchar"
                self.fab.execute(f"ALTER TABLE {self.fq(table)} ALTER COLUMN {qident(c)} {new}(max) NULL")
                self.log(f"[fabric] widened {self.schema}.{table}.{c}: {dtype}({ln}) -> {new}(max)")
                self.columns(table, refresh=True)

    # -- reads -----------------------------------------------------------------------------------
    def hwm(self, table: str, instance: str, kind: str) -> Optional[int]:
        """max(id) ('id') or max(ts) in epoch ms ('ts') for an instance; None when empty."""
        col = HWM_COL[kind]
        v = self.fab.scalar(f"SELECT MAX({col}) FROM {self.fq(table)} WHERE instance = ?", (instance,))
        if v is None:
            return None
        return dt_to_ms(v) if kind == "ts" else int(v)

    def read_table(self, table: str) -> tuple[list, list]:
        """(column names, rows) of the whole table."""
        from tools.fabric_sink.db import retry

        def go():
            cur = self.fab.cursor()
            try:
                cur.execute(f"SELECT * FROM {self.fq(table)}")
                return [d[0] for d in cur.description], [tuple(r) for r in cur.fetchall()]
            finally:
                cur.close()
        return retry(go, log=self.log, what=f"read {table}", **QUICK)

    # -- writes ----------------------------------------------------------------------------------
    def upsert(self, table: str, keys: tuple, rows: list) -> int:
        """Replace the rows with the same (ts, instance, *keys) and insert all `rows` (dicts). Returns len(rows)."""
        if not rows:
            return 0
        import pyarrow as pa
        from tools.fabric_sink.schema import qident
        have = self.columns(table)
        names = [c for c in have if c in rows[0]]
        kc = ("ts", "instance", *keys)
        rows = list({tuple(r[k] for k in kc): r for r in rows}.values())     # last version of a key wins
        for i in range(0, len(rows), CHUNK):
            part = rows[i:i + CHUNK]
            cond = " OR ".join("(" + " AND ".join(f"{qident(k)} = ?" for k in kc) + ")" for _ in part)
            self.fab.execute(f"DELETE FROM {self.fq(table)} WHERE {cond}", tuple(r[k] for r in part for k in kc))
        arrays = []
        for c in names:
            dtype = have[c][0]
            vals = [coerce(r.get(c), dtype) for r in rows]
            if dtype in INT_TYPES:
                t = pa.int64()
            elif dtype in FLOAT_TYPES:
                t = pa.float64()
            elif dtype == "bit":
                t = pa.bool_()
            elif dtype.startswith("datetime"):
                t = pa.timestamp("us")
            else:
                t = pa.string()
            arrays.append(pa.array(vals, t))
        tb = pa.Table.from_arrays(arrays, names=names)
        cur = self.fab.cursor()
        try:
            cur.bulkcopy_arrow(f"{self.schema}.{table}", tb, batch_size=0, timeout=120, column_mappings=names)
        finally:
            cur.close()
        return len(rows)
