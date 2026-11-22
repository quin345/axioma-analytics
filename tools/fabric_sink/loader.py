"""Idempotent slice loader: delete the slice's target rows, bulk-copy the new ones, count, log.

Resumable: meta.load_log decides what is done (latest row per slice key is 'ok' and the source still
has the same row count / file signature). Re-running loads only new or changed slices.
"""
from __future__ import annotations

import datetime as dt
import json
import queue
import threading
import time
from dataclasses import dataclass, field

import pyarrow as pa

from .db import Fabric, backoff_delays, retry
from .model import Slice, iso
from .schema import create_schemas_sql, create_table_sql, qident, qname

LOAD_LOG_DDL = """IF OBJECT_ID(N'meta.load_log', N'U') IS NULL
CREATE TABLE meta.load_log (
  load_id bigint IDENTITY(1,1) NOT NULL PRIMARY KEY NONCLUSTERED,
  source varchar(128) NOT NULL,
  target_table varchar(128) NOT NULL,
  slice_from datetime2(6) NULL,
  slice_to datetime2(6) NULL,
  rows_source bigint NULL,
  rows_target bigint NULL,
  status varchar(16) NOT NULL,
  started_at datetime2(3) NOT NULL,
  finished_at datetime2(3) NULL,
  detail varchar(4000) NULL
)"""
DATASETS_DDL = """IF OBJECT_ID(N'meta.datasets', N'U') IS NULL
CREATE TABLE meta.datasets (
  target_table varchar(128) NOT NULL PRIMARY KEY NONCLUSTERED,
  source varchar(128) NULL,
  description varchar(1000) NULL,
  row_count bigint NULL,
  min_ts datetime2(6) NULL,
  max_ts datetime2(6) NULL,
  last_loaded_at datetime2(3) NULL
)"""

MAX_ATTEMPTS = 4


def lit(t: dt.datetime) -> str:
    """datetime2(6) literal built from our own datetime (never from external text)."""
    return f"CAST('{t:%Y-%m-%dT%H:%M:%S.%f}' AS datetime2(6))"


def sql_str(v: str) -> str:
    return "N'" + str(v).replace("'", "''") + "'"


def delete_sql(sl: Slice, time_col) -> str:
    sch, tab = sl.target.split(".")
    w = [f"{qident(k)} = {sql_str(v)}" for k, v in sl.filters]
    if sl.lo is not None:
        w += [f"{qident(time_col)} >= {lit(sl.lo)}", f"{qident(time_col)} < {lit(sl.hi)}"]
    return f"DELETE FROM {qname(sch, tab)}" + (" WHERE " + " AND ".join(w) if w else "")


def count_sql(sl: Slice, time_col) -> str:
    return delete_sql(sl, time_col).replace("DELETE FROM", "SELECT COUNT_BIG(*) FROM", 1)


def init_db(fab: Fabric, sources: dict, log=print):
    for s in create_schemas_sql():
        fab.execute(s)
    fab.execute(LOAD_LOG_DDL)
    fab.execute(DATASETS_DDL)
    for tgt, src in sources.items():
        sch, tab = tgt.split(".")
        cols = src.describe()
        fab.execute(create_table_sql(sch, tab, cols, src.pk))
        widen_columns(fab, sch, tab, cols, log)


def widen_columns(fab: Fabric, sch: str, tab: str, cols, log=print):
    """Existing varchar/nvarchar columns narrower than the sizing now wants are ALTERed wider (never narrower)."""
    have = {r[0]: (r[1], r[2], r[3]) for r in fab.query(
        "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?", (sch, tab))}
    for c in cols:
        if not c.is_text or c.name not in have:
            continue
        dtype, cur, nullable = have[c.name]
        want = c.sql_type()
        want_n = -1 if "(max)" in want else int(want.split("(")[1].rstrip(")"))
        if cur == -1 or (want_n != -1 and want_n <= cur):
            continue
        fab.execute(f"ALTER TABLE {qname(sch, tab)} ALTER COLUMN {qident(c.name)} {want}"
                    f"{' NULL' if nullable == 'YES' else ' NOT NULL'}")
        log(f"[widen] {sch}.{tab}.{c.name}: {dtype}({cur}) -> {want}")


def done_map(fab: Fabric, target: str) -> dict:
    """{slice key: (status, rows_source, sig)} - latest log row per slice key wins."""
    rows = fab.query("SELECT status, rows_source, detail FROM meta.load_log WHERE target_table = ? "
                     "ORDER BY load_id", (target,))
    out = {}
    for status, rs, detail in rows:
        try:
            d = json.loads(detail or "{}")
        except ValueError:
            continue
        if "key" in d:
            out[d["key"]] = (status, rs, d.get("sig", ""))
    return out


def is_done(sl: Slice, done: dict) -> bool:
    got = done.get(sl.key)
    if not got or got[0] != "ok":
        return False
    if got[2] != sl.sig:
        return False
    # A source count BELOW the loaded count means QuestDB evicted rows (TTL, D-retention): Fabric is
    # the permanent copy, so never delete-and-reload a slice with fewer rows. Only growth reloads.
    return sl.rows_source is None or got[1] is None or sl.rows_source <= got[1]


@dataclass
class Stats:
    slices_ok: int = 0
    slices_failed: int = 0
    slices_skipped: int = 0
    rows: int = 0
    t0: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)


class Loader:
    def __init__(self, cfg, workers: int = 4, log=print):
        self.cfg, self.workers, self.log = cfg, workers, log
        self.fabs: list[Fabric] = []

    # -- one slice -------------------------------------------------------------------------------
    def _log_start(self, fab, src, sl) -> int:
        detail = json.dumps({"key": sl.key, "sig": sl.sig})
        rows = fab.query(
            "INSERT INTO meta.load_log (source, target_table, slice_from, slice_to, rows_source, status, "
            "started_at, detail) OUTPUT INSERTED.load_id VALUES (?, ?, "
            f"{lit(sl.lo) if sl.lo else 'NULL'}, {lit(sl.hi) if sl.hi else 'NULL'}, ?, 'running', "
            "SYSUTCDATETIME(), ?)", (src.source_label, sl.target, sl.rows_source, detail))
        return int(rows[0][0])

    def _log_end(self, fab, lid, status, rows_source, rows_target, sl, extra=""):
        detail = json.dumps({"key": sl.key, "sig": sl.sig, **({"note": extra[:500]} if extra else {})})
        fab.execute("UPDATE meta.load_log SET status = ?, rows_source = ?, rows_target = ?, "
                    "finished_at = SYSUTCDATETIME(), detail = ? WHERE load_id = ?",
                    (status, rows_source, rows_target, detail, lid))

    def load_slice(self, fab: Fabric, src, sl: Slice, tb: pa.Table) -> tuple[str, int]:
        """Replace the slice in the target. Returns (status, rows_target). Retries transient errors.

        Sources with never_shrink (QuestDB tables) never replace a slice with FEWER rows than the target holds:
        after P9 QuestDB keeps 47 h, so a slice planned at the retention edge (a partly evicted day, or a day
        the shipper filled but the load log never saw) would delete Fabric rows that exist nowhere else. Such a
        slice returns ("kept", rows in the target) without touching it or the load log."""
        n_src = tb.num_rows
        if getattr(src, "never_shrink", False):
            have = int(fab.scalar(count_sql(sl, src.time_col if sl.lo is not None else None)) or 0)
            if have > n_src:
                self.log(f"[kept] {sl.label()}: target has {have} rows, source only {n_src} (QuestDB retention): "
                         "not replaced")
                return "kept", have
        lid = self._log_start(fab, src, sl)
        names = tb.schema.names
        err = ""
        delays = list(backoff_delays(MAX_ATTEMPTS, base=5.0, cap=120.0))
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                fab.execute(delete_sql(sl, src.time_col if sl.lo is not None else None))
                if n_src:
                    cur = fab.cursor()
                    try:
                        cur.bulkcopy_arrow(sl.target, tb, batch_size=0, timeout=0, column_mappings=names)
                    finally:
                        cur.close()
                n_tgt = int(fab.scalar(count_sql(sl, src.time_col if sl.lo is not None else None)))
                if n_tgt == n_src and (sl.rows_source is None or sl.rows_source == n_src):
                    self._log_end(fab, lid, "ok", n_src, n_tgt, sl)
                    return "ok", n_tgt
                err = f"count mismatch: planned={sl.rows_source} fetched={n_src} target={n_tgt}"
                self.log(f"[warn] {sl.label()}: {err}")
                if attempt == MAX_ATTEMPTS or n_tgt == n_src:
                    break
            except Exception as e:                         # noqa: BLE001 - slice is idempotent, retry any
                err = f"{type(e).__name__}: {str(e)[:300]}"
                self.log(f"[retry] {sl.label()} attempt {attempt}/{MAX_ATTEMPTS}: {err}")
                if attempt == MAX_ATTEMPTS:
                    break
                time.sleep(delays[attempt - 1])
                try:
                    fab.connect()
                except Exception:                           # noqa: BLE001
                    pass
        self._log_end(fab, lid, "failed", n_src, None, sl, err)
        return "failed", 0

    # -- a table ---------------------------------------------------------------------------------
    def load_table(self, src, until: dt.datetime, limit: int | None = None, force: bool = False) -> Stats:
        st = Stats()
        main = Fabric(self.cfg, self.log)
        try:
            plan = src.plan(until)
            done = {} if force else done_map(main, src.target)
            todo = [s for s in plan if not is_done(s, done)]
            st.slices_skipped = len(plan) - len(todo)
            if limit:
                todo = todo[:limit]
            self.log(f"== {src.target}: {len(plan)} slices, {st.slices_skipped} up to date, {len(todo)} to load")
            if not todo:
                return st
            q: queue.Queue = queue.Queue(maxsize=self.workers)
            stop = threading.Event()

            def worker():
                fab = Fabric(self.cfg, self.log)
                try:
                    while True:
                        item = q.get()
                        if item is None:
                            return
                        sl, tb = item
                        t = time.time()
                        try:
                            status, n = self.load_slice(fab, src, sl, tb)
                        except Exception as e:             # noqa: BLE001
                            self.log(f"[error] {sl.label()}: {type(e).__name__}: {str(e)[:200]}")
                            status, n = "failed", 0
                        with st.lock:
                            if status == "ok":
                                st.slices_ok += 1
                                st.rows += n
                            elif status == "kept":
                                st.slices_skipped += 1
                            else:
                                st.slices_failed += 1
                            el = time.time() - st.t0
                            self.log(f"[{status}] {sl.label()} rows={n} {time.time() - t:.1f}s | "
                                     f"{st.slices_ok + st.slices_failed}/{len(todo)} total_rows={st.rows} "
                                     f"{st.rows / max(el, 1e-9):.0f} rows/s")
                finally:
                    fab.close()

            threads = [threading.Thread(target=worker, daemon=True) for _ in range(self.workers)]
            for t in threads:
                t.start()
            try:
                for sl in todo:
                    tb = src.fetch(sl)
                    sl = Slice(sl.target, sl.lo, sl.hi, sl.filters, tb.num_rows if sl.rows_source is None
                               else sl.rows_source, sl.sig)
                    q.put((sl, tb))
            finally:
                for _ in threads:
                    q.put(None)
                for t in threads:
                    t.join()
            return st
        finally:
            main.close()

    # -- housekeeping ----------------------------------------------------------------------------
    def finish_table(self, fab: Fabric, src):
        sch, tab = src.target.split(".")
        tc = src.time_col
        if tc and sch != "bars":
            mm = f"MIN({qident(tc)}), MAX({qident(tc)})"
        elif tc:      # SQLite text stamps: ISO strings, parsed when possible
            mm = f"TRY_CAST(MIN({qident(tc)}) AS datetime2(6)), TRY_CAST(MAX({qident(tc)}) AS datetime2(6))"
        else:
            mm = "NULL, NULL"
        n, a, b = fab.query(f"SELECT COUNT_BIG(*), {mm} FROM {qname(sch, tab)}")[0]
        fab.execute("DELETE FROM meta.datasets WHERE target_table = ?", (src.target,))
        fab.execute("INSERT INTO meta.datasets (target_table, source, description, row_count, min_ts, max_ts, "
                    "last_loaded_at) VALUES (?, ?, ?, ?, ?, ?, SYSUTCDATETIME())",
                    (src.target, src.source_label, src.description, n, a, b))
