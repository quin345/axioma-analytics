"""QuestDB wall-clock retention backstop (docs/DATA_PLATFORM.md section 3.3, phase P9, decision D8).

    python -m dataplane.qdb_retention [--dry-run] [--tables t1,t2] [--json]
    python -m dataplane.qdb_retention --drop-table bn_book_ticker_old [--unit hour|day] [--dry-run]
    python -m dataplane.qdb_retention --set-ttl [--tables t1,t2] [--dry-run] [--json]

Backstop (default mode). The tables are created PARTITION BY HOUR TTL 47 HOURS (p9.QDB_RETENTION_HOURS = 48), but QuestDB evicts by TTL only when
a commit is applied (U5): a table that receives no writes (at_* over a weekend, dp_gap, ct_* while the market is
closed) keeps its old partitions. This job drops them by wall clock. For every table in the list:

  X     = floor(now - 47 h) to the table's partition unit (HOUR: the same partitions as
          ts < dateadd('h', -48, now())); every partition that starts before X ends at or before now - 47 h
  check = Fabric coverage of every hour that would go (p9.COVERAGE: market.* for the shipped bn_* / ct_*,
          trading.* for at_*, none for the writer's dp_* metrics): count(Fabric) >= count(QuestDB) per hour
  drop  = ALTER TABLE t DROP PARTITION WHERE ts < X     (WAL-safe; X is aligned, so exactly the rows ts < X go)

A table whose coverage check fails (or cannot run: Fabric down) is NOT touched and the run exits 1, so the
systemd unit shows failed; the others are still processed. Absent tables are skipped (ct_depth / ct_spot before P5).
Every drop is logged with the partitions, row counts and time range, and verified afterwards (oldest partition
is at X or later). --dry-run runs every check (reads QuestDB and Fabric) and prints what it would drop.

--set-ttl moves the live tables to the current horizon in place (no copy, no writer stop): for every listed table
that exists, is PARTITION BY HOUR and does not already have TTL p9.TTL_H HOURS it runs
"ALTER TABLE t SET TTL 47 HOURS" (QuestDB 10.1, also on WAL tables; takes effect at the next commit/housekeeping, the
backstop covers idle tables). Idempotent: a table already at 47 HOURS is left alone. Used once when the horizon
changes (D8: 24 h -> 48 h); new tables are created with the right TTL by the writers.

--drop-table T drops a whole table that left the hot path: <t>_old after qdb_recreate, the P3 shadows bn_*_v2,
the retired bn_depth_update / bn_book_l2, and ct_tick / ct_backfill_log (Fabric-only after P9). It first checks
Fabric coverage of the table's whole range (--unit day for the large historical tables) and refuses live tables.
For ct_tick / ct_backfill_log it holds the backfill cron's lock so the daily run cannot write in between.

Configuration (env, overridden by the flags): QUESTDB_HTTP (http://127.0.0.1:9000), QDB_RETENTION_TABLES (comma
list, default p9.RETENTION_TABLES), QDB_RETENTION_KEEP_H (47), QDB_RETENTION_COVERAGE (overrides,
'table=schema.table|none,...'). Fabric credentials come from the repo .env (never logged).
Exit 0 ok, 1 a table was refused or failed, 2 the run itself failed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import nullcontext
from datetime import timedelta

from . import p9

BACKFILL_LOCK = "/run/lock/axioma-ctrader-backfill.lock"    # deploy/axioma-ctrader-backfill.cron
DROPPABLE_SUFFIXES = (p9.OLD_SUFFIX, "_v2", p9.STAGING_SUFFIX, p9.ROLLBACK_SUFFIX)


class LazyFabric:
    """Opens the Fabric connection on first use only (a run with nothing to drop never connects)."""

    def __init__(self, factory):
        self.factory, self.fab, self.error = factory, None, None

    def get(self):
        if self.fab is None and self.error is None:
            try:
                self.fab = self.factory()
            except Exception as e:                 # noqa: BLE001 - every table needing Fabric is then refused
                self.error = f"{type(e).__name__}: {str(e)[:200]}"
        return self.fab

    def close(self):
        if self.fab is not None:
            try:
                self.fab.close()
            except Exception:                      # noqa: BLE001
                pass


def _describe(parts):
    rows = sum(p["rows"] for p in parts)
    mins = [p["min"] for p in parts if p["min"] is not None]
    maxs = [p["max"] for p in parts if p["max"] is not None]
    rng = f"{p9.iso(min(mins))} .. {p9.iso(max(maxs))}" if mins and maxs else "empty"
    return rows, rng


def retain_table(db, fab, table, now, keep_h=p9.KEEP_H, overrides=None, out=print, wait=p9.wait_applied) -> dict:
    """Apply the backstop to one table. Returns a report dict with status one of
    absent | not_partitioned | nothing | would_drop | dropped | refused | error."""
    rep = dict(table=table, status="", dropped_partitions=[], rows=0)
    info = p9.table_info(db, table)
    if info is None:
        rep["status"] = "absent"
        return rep
    if info["partition"] not in p9.UNITS:
        rep["status"] = "not_partitioned"
        out(f"{table}: partition {info['partition']}: nothing the backstop can drop")
        return rep
    x = p9.retention_cutoff(now, info["partition"], keep_h)
    parts = p9.partitions(db, table)
    victims = [p for p in parts if p["start"] is not None and p["start"] < x]
    rep.update(partition=info["partition"], ttl=f"{info['ttl_value']} {info['ttl_unit']}", cutoff=p9.iso(x),
               oldest=p9.iso(p9.oldest(parts)) if p9.oldest(parts) else None)
    if not victims:
        rep["status"] = "nothing"
        return rep
    rows, rng = _describe(victims)
    rep.update(rows=rows, dropped_partitions=[p["name"] for p in victims], range=rng)
    try:
        fabric_table = p9.coverage_of(table, overrides)
    except KeyError:
        rep["status"] = "refused"
        rep["reason"] = "no coverage rule for this table (add it to p9.COVERAGE or QDB_RETENTION_COVERAGE)"
        out(f"{table}: REFUSED, {rep['reason']}")
        return rep
    mins = [p["min"] for p in victims if p["min"] is not None]
    lo = p9.floor_unit(min(mins), "HOUR") if mins else x
    f = fab.get() if (fabric_table is not None and rows) else None
    if fabric_table is not None and rows and f is None:
        cov = p9.Coverage(table, fabric_table, lo, x, error=f"Fabric unavailable: {fab.error}")
    else:
        cov = p9.check_coverage(db, f, table, fabric_table, lo, x, "hour")
    rep["coverage"] = cov.as_dict()
    wal = p9.wal_state(db, table)
    if wal and wal["suspended"]:
        rep["status"] = "refused"
        rep["reason"] = "WAL suspended: " + wal["error"][:200]
    elif not cov.ok:
        rep["status"] = "refused"
        rep["reason"] = cov.summary()
    if rep["status"] == "refused":
        out(f"{table}: REFUSED to drop {len(victims)} partition(s), {rows} rows ({rng}): {rep['reason']}")
        return rep
    sql = f"ALTER TABLE {table} DROP PARTITION WHERE {info['ts']} < '{p9.iso(x)}'"
    rep["sql"] = sql
    if db.dry_run:
        rep["status"] = "would_drop"
        out(f"{table}: would drop {len(victims)} partition(s) {', '.join(rep['dropped_partitions'][:6])}"
            f"{' ...' if len(victims) > 6 else ''}, {rows} rows ({rng}); {cov.summary()}")
        out(f"  sql: {sql}")
        return rep
    try:
        db.ddl(sql)
        wait(db, table)
        left = p9.oldest(p9.partitions(db, table))
    except Exception as e:                         # noqa: BLE001 - reported per table
        rep["status"] = "error"
        rep["reason"] = f"{type(e).__name__}: {str(e)[:300]}"
        out(f"{table}: drop FAILED: {rep['reason']}")
        return rep
    if left is not None and left < x:
        rep["status"] = "error"
        rep["reason"] = f"oldest partition {p9.iso(left)} still before the cutoff after the drop"
        out(f"{table}: {rep['reason']}")
        return rep
    rep["status"] = "dropped"
    rep["oldest"] = p9.iso(left) if left else None
    out(f"{table}: dropped {len(victims)} partition(s) {', '.join(rep['dropped_partitions'][:6])}"
        f"{' ...' if len(victims) > 6 else ''}, {rows} rows ({rng}); {cov.summary()}; oldest now {rep['oldest']}")
    return rep


def run_backstop(db, fab, tables, now, keep_h=p9.KEEP_H, overrides=None, out=print, wait=p9.wait_applied) -> dict:
    report = dict(mode="backstop", now=p9.iso(now), keep_h=keep_h, dry_run=bool(db.dry_run), tables={})
    for t in tables:
        try:
            rep = retain_table(db, fab, t, now, keep_h, overrides, out, wait)
        except Exception as e:                     # noqa: BLE001 - one table must not stop the others
            rep = dict(table=t, status="error", reason=f"{type(e).__name__}: {str(e)[:300]}")
            out(f"{t}: FAILED: {rep['reason']}")
        report["tables"][t] = rep
    counts = {}
    for r in report["tables"].values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    report["counts"] = counts
    report["ok"] = not any(r["status"] in ("refused", "error") for r in report["tables"].values())
    out("summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + ("" if report["ok"] else "  -> FAIL"))
    return report


def set_ttl_table(db, table, ttl_h=p9.TTL_H, out=print) -> dict:
    """ALTER TABLE t SET TTL <ttl_h> HOURS. Status: absent | not_hour | already | would_set | set | error."""
    rep = dict(table=table, status="")
    info = p9.table_info(db, table)
    if info is None:
        rep["status"] = "absent"
        return rep
    rep["ttl"] = f"{info['ttl_value']} {info['ttl_unit']}"
    if info["partition"] != "HOUR":
        rep["status"] = "not_hour"
        out(f"{table}: partition {info['partition']}, not HOUR: left alone")
        return rep
    if p9.is_hour_ttl(info, ttl_h):
        rep["status"] = "already"
        out(f"{table}: already TTL {ttl_h} HOURS")
        return rep
    sql = f"ALTER TABLE {table} SET TTL {int(ttl_h)} HOURS"
    rep["sql"] = sql
    if db.dry_run:
        rep["status"] = "would_set"
        out(f"{table}: TTL {rep['ttl']} -> {ttl_h} HOURS")
        out(f"  sql: {sql}")
        return rep
    try:
        db.ddl(sql)
        after = p9.table_info(db, table)
        if not (after and after["ttl_value"] == ttl_h and after["ttl_unit"].startswith("HOUR")):
            raise RuntimeError(f"TTL is {after and (after['ttl_value'], after['ttl_unit'])} after the ALTER")
    except Exception as e:                         # noqa: BLE001 - reported per table
        rep["status"] = "error"
        rep["reason"] = f"{type(e).__name__}: {str(e)[:300]}"
        out(f"{table}: SET TTL FAILED: {rep['reason']}")
        return rep
    rep["status"] = "set"
    out(f"{table}: TTL {rep['ttl']} -> {ttl_h} HOURS")
    return rep


def run_set_ttl(db, tables, ttl_h=p9.TTL_H, out=print) -> dict:
    report = dict(mode="set-ttl", ttl_h=ttl_h, dry_run=bool(db.dry_run), tables={})
    for t in tables:
        try:
            rep = set_ttl_table(db, t, ttl_h, out)
        except Exception as e:                     # noqa: BLE001 - one table must not stop the others
            rep = dict(table=t, status="error", reason=f"{type(e).__name__}: {str(e)[:300]}")
            out(f"{t}: FAILED: {rep['reason']}")
        report["tables"][t] = rep
    counts = {}
    for r in report["tables"].values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    report["counts"] = counts
    report["ok"] = not any(r["status"] == "error" for r in report["tables"].values())
    out("summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + ("" if report["ok"] else "  -> FAIL"))
    return report


def droppable(table) -> bool:
    """Only tables that left the hot path may be dropped whole; never a live table of the retention list."""
    if table in p9.RETENTION_TABLES:
        return False
    return table in p9.FABRIC_ONLY or table in p9.LEGACY or table.endswith(DROPPABLE_SUFFIXES)


def table_lock(table):
    if table in p9.FABRIC_ONLY:
        return BACKFILL_LOCK
    return None


def _span(db, table):
    n, a, b = db.q(f"SELECT count(), min(ts), max(ts) FROM {table}")[0]
    return int(n or 0), p9.parse_qts(a), p9.parse_qts(b)


def drop_table(db, fab, table, unit=None, overrides=None, out=print, force_no_coverage=False,
               lock=p9.held_lock, wait_lock_s=900.0) -> dict:
    """DROP TABLE after a Fabric coverage check of its whole range. Report status:
    absent | refused | would_drop | dropped | error."""
    rep = dict(table=table, mode="drop-table", status="")
    if not droppable(table):
        rep.update(status="refused", reason="not a retired table (only <t>_old, <t>_v2, <t>_p9new, ct_tick, "
                                            "ct_backfill_log, bn_depth_update, bn_book_l2 may be dropped whole)")
        out(f"{table}: REFUSED: {rep['reason']}")
        return rep
    if p9.table_info(db, table) is None:
        rep["status"] = "absent"
        out(f"{table}: absent, nothing to do")
        return rep
    unit = unit or ("day" if table in p9.FABRIC_ONLY else "hour")
    lock_path = table_lock(table)
    ctx = lock(lock_path, wait_lock_s) if (lock_path and not db.dry_run) else nullcontext()
    try:
        with ctx:
            n, a, b = _span(db, table)
            rep.update(rows=n, min=a and p9.iso(a), max=b and p9.iso(b), unit=unit)
            try:
                fabric_table = p9.coverage_of(table, overrides)
            except KeyError:
                fabric_table = "?"
            if n and fabric_table == "?":
                cov = p9.Coverage(table, None, None, None, error="no coverage rule for this table")
            elif n and fabric_table is not None:
                lo = p9.floor_unit(a, unit.upper())
                hi = p9.floor_unit(b, unit.upper()) + (timedelta(hours=1) if unit == "hour" else timedelta(days=1))
                f = fab.get()
                cov = (p9.check_coverage(db, f, table, fabric_table, lo, hi, unit) if f is not None else
                       p9.Coverage(table, fabric_table, lo, hi, unit, error=f"Fabric unavailable: {fab.error}"))
            else:
                cov = p9.Coverage(table, None, None, None)
            rep["coverage"] = cov.as_dict()
            out(f"{table}: {n} rows ({rep['min']} .. {rep['max']}); {cov.summary()}")
            if not cov.ok and not force_no_coverage:
                rep.update(status="refused", reason=cov.summary())
                out(f"{table}: REFUSED (Fabric does not hold every {unit} of it; --force-no-coverage overrides)")
                return rep
            if not cov.ok:
                out(f"{table}: WARNING dropping without full Fabric coverage (--force-no-coverage)")
            sql = f"DROP TABLE {table}"
            rep["sql"] = sql
            if db.dry_run:
                rep["status"] = "would_drop"
                out(f"{table}: would run: {sql}")
                return rep
            if _span(db, table)[0] != n:
                rep.update(status="refused", reason="row count changed during the check (is something writing it?)")
                out(f"{table}: REFUSED: {rep['reason']}")
                return rep
            db.ddl(sql)
            if p9.table_info(db, table) is not None:
                raise RuntimeError("table still listed after DROP TABLE")
            rep["status"] = "dropped"
            out(f"{table}: dropped ({n} rows)")
            return rep
    except Exception as e:                         # noqa: BLE001
        rep.update(status="error", reason=f"{type(e).__name__}: {str(e)[:300]}")
        out(f"{table}: FAILED: {rep['reason']}")
        return rep


def main(argv=None) -> int:
    e = os.environ
    ap = argparse.ArgumentParser(prog="python -m dataplane.qdb_retention", description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="run every check, print what would be dropped, change nothing")
    ap.add_argument("--tables", default=e.get("QDB_RETENTION_TABLES", ",".join(p9.RETENTION_TABLES)))
    ap.add_argument("--keep-h", type=float, default=float(e.get("QDB_RETENTION_KEEP_H", p9.KEEP_H)),
                    help="rows younger than this always stay (D8: 47)")
    ap.add_argument("--coverage", default=e.get("QDB_RETENTION_COVERAGE", ""),
                    help="overrides 'table=schema.table|none,...' of p9.COVERAGE")
    ap.add_argument("--set-ttl", action="store_true",
                    help=f"ALTER TABLE t SET TTL {p9.TTL_H} HOURS on every listed table (idempotent; with --dry-run only prints)")
    ap.add_argument("--drop-table", help="drop this retired table whole, after a Fabric coverage check")
    ap.add_argument("--unit", choices=("hour", "day"), help="--drop-table: coverage granularity (default hour; day "
                                                            "for ct_tick / ct_backfill_log)")
    ap.add_argument("--force-no-coverage", action="store_true", help="--drop-table even if Fabric is short (logged)")
    ap.add_argument("--questdb", default=e.get("QUESTDB_HTTP", "http://127.0.0.1:9000"))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.keep_h < p9.KEEP_H:
        print(f"--keep-h below {p9.KEEP_H} would break the {p9.KEEP_H} h completeness readers rely on (D8)",
              file=sys.stderr)
        return 2
    out = (lambda *_: None) if a.json else (lambda s: print(s, flush=True))
    db = p9.Admin(a.questdb, dry_run=a.dry_run, log=out)
    fab = LazyFabric(p9.open_fabric)
    try:
        overrides = p9.parse_coverage_overrides(a.coverage)
        now = p9.utcnow()
        if a.set_ttl:
            out(f"qdb-retention --set-ttl {p9.TTL_H} HOURS{' (dry run)' if a.dry_run else ''}")
            rep = run_set_ttl(db, p9.parse_tables(a.tables), p9.TTL_H, out)
            ok = rep["ok"]
        elif a.drop_table:
            rep = drop_table(db, fab, p9.parse_tables(a.drop_table)[0], a.unit, overrides, out, a.force_no_coverage)
            ok = rep["status"] in ("dropped", "would_drop", "absent")
        else:
            out(f"qdb-retention {p9.iso(now)} keep {a.keep_h:g} h{' (dry run)' if a.dry_run else ''}")
            rep = run_backstop(db, fab, p9.parse_tables(a.tables), now, a.keep_h, overrides, out)
            ok = rep["ok"]
    except SystemExit:
        raise
    except Exception as ex:                        # noqa: BLE001
        print(f"retention failed to run: {ex!r}", file=sys.stderr)
        return 2
    finally:
        fab.close()
    if a.json:
        print(json.dumps(rep, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
