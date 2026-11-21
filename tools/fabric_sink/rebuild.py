"""Rebuild existing tables to the mirroring-friendly layout (rule D3: PK rowstore, never columnstore).

For each table whose layout differs: create <t>__pk, copy slice by slice inside Fabric (INSERT ... SELECT,
no QuestDB traffic) using the slices recorded in meta.load_log, verify per-day count/min/max/sum old vs new,
swap with sp_rename in one transaction, drop the old table, and re-point the load_log rows so incremental
loads keep working. Resumable: copy progress is in meta.load_log under target '<t>__pk'.
"""
from __future__ import annotations

import json
import queue
import threading
import time

from .db import Fabric
from .loader import Loader, count_sql, delete_sql, done_map, is_done
from .model import Slice
from .schema import create_table_sql, qident, qname
from .verify import compare, target_stats


class _Src:
    def __init__(self, label, time_col):
        self.source_label, self.time_col = label, time_col


def layout(fab: Fabric, sch: str, tab: str):
    rows = fab.query("SELECT i.type, i.is_primary_key FROM sys.indexes i WHERE i.object_id = OBJECT_ID(?)",
                     (f"{sch}.{tab}",))
    if not rows:
        return None
    return {"pk": any(r[1] for r in rows), "cs": any(r[0] in (5, 6) for r in rows),
            "ci": any(r[0] == 1 and not r[1] for r in rows)}


def needs_rebuild(lay, src) -> bool:
    return bool(lay and (lay["cs"] or lay["pk"] != bool(src.pk) or (not src.pk and lay["ci"])))


def logged_slices(fab: Fabric, target: str) -> list[Slice]:
    """Latest log row per slice key; only the ok ones."""
    rows = fab.query("SELECT status, rows_source, detail FROM meta.load_log WHERE target_table = ? "
                     "ORDER BY load_id", (target,))
    last = {}
    for status, rs, detail in rows:
        d = json.loads(detail or "{}")
        if "key" in d:
            last[d["key"]] = (status, rs, d.get("sig", ""))
    sl = [Slice.from_key(target, k, rs, sig) for k, (st, rs, sig) in last.items() if st == "ok"]
    return drop_superseded(sl)


def drop_superseded(sl: list[Slice]) -> list[Slice]:
    """Older slices of a growing period (month up to 03:00, later up to 04:00; hours inside a later day) are
    covered by a newer slice with the same filters: copying both would duplicate rows in a heap."""
    out = []
    for s in sl:
        if s.lo is not None and any(t is not s and t.filters == s.filters and t.lo is not None and t.lo <= s.lo
                                    and t.hi >= s.hi and (t.lo, t.hi) != (s.lo, s.hi) for t in sl):
            continue
        out.append(s)
    return out


def copy_sql(old: Slice, new_t: str, cols, pk, time_col) -> str:
    names = ", ".join(qident(c.name) for c in cols)
    sch, tab = old.target.split(".")
    nsch, ntab = new_t.split(".")
    where = delete_sql(old, time_col).split(" WHERE ", 1)
    w = f" WHERE {where[1]}" if len(where) == 2 else ""
    order = f" ORDER BY {', '.join(qident(k) for k in pk)}" if pk else ""
    return f"INSERT INTO {qname(nsch, ntab)} ({names}) SELECT {names} FROM {qname(sch, tab)}{w}{order}"


def rebuild_table(cfg, src, workers: int = 2, log=print) -> str:
    sch, tab = src.target.split(".")
    new = f"{tab}__pk"
    new_t = f"{sch}.{new}"
    fab = Fabric(cfg, log)
    ld = Loader(cfg, workers, log)
    t0 = time.time()
    try:
        lay = layout(fab, sch, tab)
        if not needs_rebuild(lay, src):
            return "already in target layout" if lay else "missing"
        cols = src.describe()
        fab.execute(create_table_sql(sch, new, cols, src.pk, f"pk_{tab}__pk"))
        old_slices = logged_slices(fab, src.target)
        done = done_map(fab, new_t)
        todo = [s for s in old_slices
                if not is_done(Slice(new_t, s.lo, s.hi, s.filters, s.rows_source, s.sig), done)]
        log(f"== rebuild {src.target}: {len(old_slices)} slices, {len(todo)} to copy ({workers} workers)")
        q: queue.Queue = queue.Queue()
        for s in todo:
            q.put(s)
        errors, lock, ndone, rows_done = [], threading.Lock(), [0], [0]

        def work():
            f = Fabric(cfg, log)
            try:
                while True:
                    try:
                        s = q.get_nowait()
                    except queue.Empty:
                        return
                    ns = Slice(new_t, s.lo, s.hi, s.filters, s.rows_source, s.sig)
                    tc = src.time_col if s.lo is not None else None
                    lid = ld._log_start(f, _Src(f"fabric:{src.target}", tc), ns)
                    try:
                        n_old = int(f.scalar(count_sql(s, tc)))
                        f.execute(delete_sql(ns, tc))
                        f.execute(copy_sql(s, new_t, cols, src.pk, tc))
                        n_new = int(f.scalar(count_sql(ns, tc)))
                        ok = n_old == n_new and (s.rows_source is None or s.rows_source == n_old)
                        ld._log_end(f, lid, "ok" if ok else "failed", n_old, n_new, ns,
                                    "" if ok else f"copy count old={n_old} new={n_new}")
                        if not ok:
                            raise RuntimeError(f"{s.label()}: old={n_old} new={n_new} planned={s.rows_source}")
                        with lock:
                            ndone[0] += 1
                            rows_done[0] += n_new
                            log(f"[copied] {s.label()} rows={n_new} | {ndone[0]}/{len(todo)} total={rows_done[0]} "
                                f"{rows_done[0] / max(time.time() - t0, 1e-9):.0f} rows/s")
                    except Exception as e:                      # noqa: BLE001
                        ld._log_end(f, lid, "failed", s.rows_source, None, ns, str(e)[:400])
                        with lock:
                            errors.append(f"{s.label()}: {e}")
                            log(f"[failed] {s.label()}: {str(e)[:200]}")
            finally:
                f.close()

        ths = [threading.Thread(target=work) for _ in range(workers)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        if errors:
            return f"FAILED: {len(errors)} slices (see log); old table untouched"
        # whole-table comparison old vs new before the swap
        res = compare(target_stats(fab, src, None, src.target), target_stats(fab, src, None, new_t), src.target)
        if not res.ok:
            return "FAILED compare: " + "; ".join(res.problems[:3]) + "; old table untouched"
        n_old = res.src_rows
        fab.execute(f"BEGIN TRANSACTION; EXEC sp_rename N'{sch}.{tab}', N'{tab}__old'; "
                    f"EXEC sp_rename N'{sch}.{new}', N'{tab}'; COMMIT TRANSACTION;")
        fab.execute(f"DROP TABLE {qname(sch, tab + '__old')}")
        fab.execute(f"EXEC sp_rename N'{sch}.{tab}.pk_{tab}__pk', N'pk_{tab}', N'INDEX'") if src.pk else None
        fab.execute("UPDATE meta.load_log SET target_table = ? WHERE target_table = ?",
                    (src.target + "@pre-pk", src.target))
        fab.execute("UPDATE meta.load_log SET target_table = ? WHERE target_table = ?", (src.target, new_t))
        fab.execute("INSERT INTO meta.load_log (source, target_table, rows_source, rows_target, status, started_at, "
                    "finished_at, detail) VALUES (?, ?, ?, ?, 'ok', SYSUTCDATETIME(), SYSUTCDATETIME(), ?)",
                    (f"fabric:{src.target}", src.target, n_old, res.tgt_rows,
                     json.dumps({"op": "rebuild to PK rowstore (mirroring rule D3)", "seconds": int(time.time() - t0)})))
        ld.finish_table(fab, src)
        return f"rebuilt {res.tgt_rows:,} rows in {time.time() - t0:.0f}s"
    finally:
        fab.close()
