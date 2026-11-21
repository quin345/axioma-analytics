"""Journal -> Fabric `trading.*` (P7a). Same tables, keys and row mapping as the QuestDB sync (sync.py), with its
own high-water marks read back from Fabric, so a Fabric outage never affects QuestDB and the next run catches up.

  append tables (fills, trades, risk_events, transitions): journal id > max(id) in Fabric for the instance
  window tables (signals, orders, bars): rows from (max(ts) in Fabric - window) on, replaced by key
  full tables (runs, schema_version): everything, replaced by key (tiny)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from . import journal_src as js
from .fabric import FabricStore, ms_to_dt
from .sync import SPECS, Spec, qname

log = logging.getLogger("trade_warehouse.fabric_sync")


@dataclass
class FabricResult:
    written: int = 0
    skipped_no_ts: int = 0
    added_columns: list = field(default_factory=list)
    error: str = ""


class FabricSyncer:
    def __init__(self, store: FabricStore, window_ms: int = 6 * 3_600_000, batch: int = 2000, prefix: str = ""):
        self.store, self.window_ms, self.batch, self.prefix = store, window_ms, batch, prefix

    def tname(self, spec: Spec) -> str:
        return f"{self.prefix}{spec.table}"

    def _ensure(self, spec: Spec, jcols: dict) -> list:
        t = self.tname(spec)
        renamed = {qname(c): d for c, d in jcols.items()}
        if not self.store.columns(t):
            self.store.create_table(t, renamed, tuple(qname(k) for k in spec.keys))
            return []
        return self.store.add_columns(t, renamed)

    def _where(self, spec: Spec, conn, instance: str, jcols: dict) -> tuple[str, tuple]:
        t = self.tname(spec)
        if spec.mode == "append" and "id" in jcols:
            hw = self.store.hwm(t, instance, "id")
            top = conn.execute(f'SELECT MAX(id) FROM "{spec.journal}"').fetchone()[0]
            if hw is None or top is None or top < hw:      # empty, or a recreated journal: send everything
                return "", ()
            return "id > ?", (int(hw),)
        if spec.mode == "window":
            col = next((c for c in spec.ts_cols if c in jcols), None)
            hw = self.store.hwm(t, instance, "ts")
            if col and hw is not None:
                return f"{col} >= ?", (hw - self.window_ms,)
        return "", ()

    def sync_table(self, conn, inst: js.Instance, spec: Spec, jcols: dict, modes: dict) -> FabricResult:
        res = FabricResult()
        t = self.tname(spec)
        res.added_columns = self._ensure(spec, jcols)
        keys = tuple(qname(k) for k in spec.keys)
        where, args = self._where(spec, conn, inst.name, jcols)
        for batch in js.read_batches(conn, spec.journal, where, args, self.batch):
            out = []
            for r in batch:
                ts = next((r.get(c) for c in spec.ts_cols if r.get(c) is not None), None)
                if ts is None and spec.mode == "full":
                    ts = 0                       # e.g. schema_version 1 of a pre-existing journal has no time
                if ts is None:
                    res.skipped_no_ts += 1
                    continue
                row = {"ts": ms_to_dt(ts), "instance": inst.name, "timeframe": inst.timeframe,
                       "run_mode": modes.get(r.get("run_id"))}
                row.update({qname(c): r.get(c) for c in jcols})
                out.append(row)
            if out:
                self.store.fit_text(t, out, ("ts", "instance", *keys))
                res.written += self.store.upsert(t, keys, out)
        return res

    def sync_instance(self, inst: js.Instance) -> dict[str, FabricResult]:
        out: dict[str, FabricResult] = {}
        conn = js.connect_ro(inst.db_path)
        try:
            modes = {r["run_id"]: str(r["mode"] or "").upper()
                     for r in conn.execute("SELECT run_id, mode FROM runs")} if js.table_columns(conn, "runs") else {}
            for spec in SPECS:
                cols = js.table_columns(conn, spec.journal)
                if not cols:
                    continue
                try:
                    out[spec.journal] = self.sync_table(conn, inst, spec, dict(cols), modes)
                except Exception as e:                       # noqa: BLE001 - one table must not stop the others
                    log.warning("fabric sync %s/%s failed: %s: %s", inst.name, spec.journal, type(e).__name__,
                                str(e)[:300])
                    out[spec.journal] = FabricResult(error=f"{type(e).__name__}: {str(e)[:200]}")
        finally:
            conn.close()
        return out

    def sync(self, instances: list[js.Instance]) -> dict[str, dict[str, FabricResult]]:
        return {i.name: self.sync_instance(i) for i in instances}
