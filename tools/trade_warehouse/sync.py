"""Incremental, idempotent, schema-tolerant sync of every instance journal into QuestDB.

Tables (one per journal table, every row tagged with instance / timeframe / run_mode):

  journal      QuestDB         designated ts          dedup keys                  incremental by
  runs         at_run          started_ms             ts, instance, run_id        full resend (tiny; ended_ms changes)
  signals      at_signal       slot_end_ms            ts, instance, signal_id     ts window (rows are updated 1 slot later)
  orders       at_order        ts_ms                  ts, instance, client_order_id  ts window (status updates)
  fills        at_fill         ts_ms                  ts, instance, id            id high-water mark (append-only)
  trades       at_trade        exit_ms                ts, instance, id            id high-water mark
  risk_events  at_risk_event   ts_ms                  ts, instance, id            id high-water mark
  transitions  at_transition   ts_ms                  ts, instance, id            id high-water mark
  bars         at_bar          slot_end_ms            ts, instance, symbol_id     ts window (repair rewrites)
  schema_version at_schema_version applied_ms         ts, instance, version       full resend (journal schema v2+)

runs.instance (schema v2) is NULL on runs older than the migration; the warehouse `instance` column is always
the instance name resolved at discovery (runs.instance, else config_json instance_name, else INSTANCE.json),
and the journal's own column is kept as j_instance.

The high-water marks are read back from QuestDB itself (max(id) / max(ts) per instance), so there is no
local state file; QuestDB DEDUP UPSERT makes any overlap or full re-run harmless (idempotent).

Schema tolerance: every journal column is mirrored. A column that appears later in a journal is added
to the QuestDB table (ALTER TABLE ADD COLUMN) with a type mapped from its SQLite declared type
(INT -> LONG, REAL/FLOAT/DOUBLE -> DOUBLE, anything else -> VARCHAR). A journal column whose name clashes
with a warehouse column (ts, instance, timeframe, run_mode) is stored as j_<name>.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Optional

from dataplane import p9                      # QDB_RETENTION_HOURS / TTL_H: the one source of the hot-store horizon

from . import journal_src as js
from .questdb import QuestDB, QuestDBError, ilp_line

log = logging.getLogger("trade_warehouse.sync")

RESERVED = ("ts", "instance", "timeframe", "run_mode")
# P9 (docs/DATA_PLATFORM.md section 3.3, D8): QuestDB at_* hold the last day only (execution monitoring); the
# permanent copy is Fabric trading.* (fabric_sync.py). CLI default --qdb-horizon-h 48 = p9.QDB_RETENTION_HOURS (see Syncer.horizon_ms).
AT_PARTITION = f"PARTITION BY HOUR TTL {p9.TTL_H} HOURS WAL"


@dataclass(frozen=True)
class Spec:
    journal: str
    table: str
    ts_cols: tuple          # designated timestamp: first non-null of these (epoch ms)
    keys: tuple             # dedup keys besides ts and instance
    mode: str               # "full" | "window" | "append"


SPECS = (
    Spec("runs", "at_run", ("started_ms",), ("run_id",), "full"),
    Spec("signals", "at_signal", ("slot_end_ms", "ts_ms"), ("signal_id",), "window"),
    Spec("orders", "at_order", ("ts_ms",), ("client_order_id",), "window"),
    Spec("fills", "at_fill", ("ts_ms",), ("id",), "append"),
    Spec("trades", "at_trade", ("exit_ms", "entry_ms"), ("id",), "append"),
    Spec("risk_events", "at_risk_event", ("ts_ms",), ("id",), "append"),
    Spec("transitions", "at_transition", ("ts_ms",), ("id",), "append"),
    Spec("bars", "at_bar", ("slot_end_ms",), ("symbol_id",), "window"),
    Spec("schema_version", "at_schema_version", ("applied_ms",), ("version",), "full"),
)
SPEC_BY_JOURNAL = {s.journal: s for s in SPECS}


def qtype(sqlite_decl: str) -> str:
    d = (sqlite_decl or "").upper()
    if "INT" in d:
        return "LONG"
    if any(x in d for x in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE"
    return "VARCHAR"


def qname(col: str) -> str:
    c = col.lower()
    return f"j_{c}" if c in RESERVED else c


@dataclass
class TableResult:
    read: int = 0
    written: int = 0
    skipped_no_ts: int = 0
    added_columns: list = field(default_factory=list)


class Syncer:
    def __init__(self, db: QuestDB, prefix: str = "", window_ms: int = 6 * 3_600_000, batch: int = 2000,
                 horizon_ms: Optional[int] = None, now_ms=None):
        self.db = db
        self.prefix = prefix              # tests use a throwaway prefix
        self.window_ms = window_ms        # re-read this much before the newest synced ts (mutable tables)
        self.batch = batch
        # P9: QuestDB keeps 47 h (TTL), so rows older than horizon_ms are never sent (they would be evicted in the
        # same commit). Without it an instance with no row in the last 47 h has no high-water mark left in QuestDB
        # and its whole journal would be re-sent every 5 minutes. None = no limit (tests, a full rebuild).
        self.horizon_ms = horizon_ms
        self.now_ms = now_ms or (lambda: int(time.time() * 1000))

    def tname(self, spec: Spec) -> str:
        return f"{self.prefix}{spec.table}"

    # ---- schema ----
    def ensure_table(self, spec: Spec, jcols: dict[str, str]) -> tuple[dict[str, str], list[str]]:
        """Create the table if needed and add missing columns. Returns ({qcol: QTYPE}, added columns)."""
        t = self.tname(spec)
        have = self.db.columns(t)
        if not have:
            key_defs = ", ".join(f"{qname(k)} {qtype(jcols.get(k, 'TEXT'))}" for k in spec.keys)
            self.db.exec(f"CREATE TABLE IF NOT EXISTS {t} (ts TIMESTAMP, instance SYMBOL, timeframe SYMBOL, "
                         f"run_mode SYMBOL, {key_defs}) TIMESTAMP(ts) {AT_PARTITION} "
                         f"DEDUP UPSERT KEYS(ts, instance, {', '.join(qname(k) for k in spec.keys)})")
            have = self.db.columns(t)
        lower = {c.lower(): ty for c, ty in have.items()}
        added = []
        for c, decl in jcols.items():
            q = qname(c)
            if q not in lower:
                ty = qtype(decl)
                self.db.exec(f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS {q} {ty}")
                lower[q] = ty
                added.append(q)
        return lower, added

    # ---- high-water marks ----
    def _hwm(self, spec: Spec, instance: str, expr: str):
        try:
            return self.db.scalar(f"SELECT {expr} FROM {self.tname(spec)} WHERE instance = '{_q(instance)}'")
        except QuestDBError:
            return None

    def _where(self, spec: Spec, conn, instance: str, jcols: dict) -> tuple[str, tuple]:
        where, args = self._hwm_where(spec, conn, instance, jcols)
        cols = [c for c in spec.ts_cols if c in jcols]
        if self.horizon_ms is None or not cols:
            return where, args
        expr = f'"{cols[0]}"' if len(cols) == 1 else "COALESCE(" + ", ".join(f'"{c}"' for c in cols) + ")"
        cond = f"{expr} >= ?"
        return (f"({where}) AND {cond}" if where else cond), (*args, self.now_ms() - self.horizon_ms)

    def _hwm_where(self, spec: Spec, conn, instance: str, jcols: dict) -> tuple[str, tuple]:
        if spec.mode == "append" and "id" in jcols:
            hw = self._hwm(spec, instance, "max(id)")
            top = conn.execute(f'SELECT MAX(id) FROM "{spec.journal}"').fetchone()[0]
            if hw is None or top is None or top < hw:      # empty, or a recreated journal: send everything
                return "", ()
            return "id > ?", (int(hw),)
        if spec.mode == "window":
            col = next((c for c in spec.ts_cols if c in jcols), None)
            hw = self._hwm(spec, instance, "max(ts)")
            if col and hw:
                hw_ms = _iso_to_ms(hw)
                if hw_ms is not None:
                    return (f"{col} >= ?", (hw_ms - self.window_ms,))
        return "", ()

    # ---- one instance ----
    def sync_instance(self, inst: js.Instance) -> dict[str, TableResult]:
        out: dict[str, TableResult] = {}
        conn = js.connect_ro(inst.db_path)
        try:
            modes = {r["run_id"]: str(r["mode"] or "").upper()
                     for r in conn.execute("SELECT run_id, mode FROM runs")} if js.table_columns(conn, "runs") else {}
            for spec in SPECS:
                cols = js.table_columns(conn, spec.journal)
                if not cols:
                    continue
                out[spec.journal] = self._sync_table(conn, inst, spec, dict(cols), modes)
        finally:
            conn.close()
        return out

    def _sync_table(self, conn: sqlite3.Connection, inst: js.Instance, spec: Spec, jcols: dict,
                    modes: dict) -> TableResult:
        res = TableResult()
        types, res.added_columns = self.ensure_table(spec, jcols)
        where, args = self._where(spec, conn, inst.name, jcols)
        t = self.tname(spec)
        for rows in js.read_batches(conn, spec.journal, where, args, self.batch):
            lines = []
            for r in rows:
                res.read += 1
                ts = next((r.get(c) for c in spec.ts_cols if r.get(c) is not None), None)
                if ts is None and spec.mode == "full":
                    ts = 0                       # e.g. schema_version 1 of a pre-existing journal has no time
                if ts is None:
                    res.skipped_no_ts += 1
                    continue
                fields = {qname(c): r.get(c) for c in jcols}
                lines.append(ilp_line(t, {"instance": inst.name, "timeframe": inst.timeframe,
                                          "run_mode": modes.get(r.get("run_id"))},
                                      fields, types, int(ts) * 1000))
            res.written += self.db.write(lines)
        return res

    def sync(self, instances: list[js.Instance]) -> dict[str, dict[str, TableResult]]:
        return {i.name: self.sync_instance(i) for i in instances}


def _q(s: str) -> str:
    return str(s).replace("'", "''")


def _iso_to_ms(v) -> Optional[int]:
    from datetime import datetime
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v) // 1000
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None
