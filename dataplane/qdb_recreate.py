"""Recreate one QuestDB table as PARTITION BY HOUR TTL 23 HOURS WAL, keeping only the last 23 h (phase P9, D8).

    python -m dataplane.qdb_recreate --table bn_book_ticker [--step all|copy|swap] [--dry-run]

QuestDB cannot change the partition unit with ALTER (docs/DATA_PLATFORM.md section 3.3), so the table is rebuilt
under the same name with the same columns, column types, symbol settings and DEDUP UPSERT KEYS (taken from SHOW
CREATE TABLE; only the PARTITION BY clause changes). The rows older than 23 h stay in <t>_old (and in Fabric) until
they are dropped by hand with "qdb_retention --drop-table <t>_old", which checks Fabric coverage first.

Steps (each step re-checks its preconditions; nothing is ever dropped by this tool):

  copy   writer may keep running. CREATE TABLE <t>_p9new (... PARTITION BY HOUR TTL 23 HOURS WAL DEDUP ...);
         INSERT INTO <t>_p9new SELECT ... FROM <t> one hour at a time from C = floor_hour(now - 23 h) (exactly
         the hours the TTL keeps). Only for tables with DEDUP keys (the swap re-copies hours that changed).
  swap   the writer must be stopped (qdb-writer tables: systemctl is-active must say inactive; at_* tables: this
         tool holds the trade-warehouse cron's flock, the cron simply skips a 5-minute run). Waits until the old
         table's WAL is applied, compares hourly counts <t> vs <t>_p9new for every hour the TTL keeps, re-copies
         the hours that differ (rows that arrived after the copy), compares again (must be equal), then
         RENAME TABLE <t> TO <t>_old; RENAME TABLE <t>_p9new TO <t>. If the second rename fails the first one is
         undone. Restart the writer afterwards: it resumes from its JetStream cursor (the bus retained every
         message while it was stopped) and DEDUP absorbs any overlap.
  all    copy + swap in one go with the writer stopped from the start (small tables, at_*, tables without DEDUP).

--dry-run prints the new DDL, the hours and rows that would be copied, the preconditions (writer state, _old /
_p9new absent) and every statement it would run; it executes nothing. Exit 0 done (or dry run clean), 1 a
precondition or verification failed (nothing renamed), 2 the tool failed to run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import nullcontext
from datetime import timedelta

from . import p9

FAR = timedelta(days=3650)       # upper bound for "every row from C on" (future-stamped rows included)

_PART = re.compile(r"PARTITION\s+BY\s+\w+(\s+TTL\s+\d+\s+\w+)?(\s+(BYPASS\s+)?WAL)?", re.IGNORECASE)
_NAME = re.compile(r"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?['\"]?([A-Za-z0-9_.]+)['\"]?\s*\(", re.IGNORECASE)
_KEYS = re.compile(r"UPSERT\s+KEYS\s*\(([^)]*)\)", re.IGNORECASE)


def dedup_keys(ddl: str) -> tuple:
    m = _KEYS.search(ddl)
    return tuple(k.strip() for k in m.group(1).split(",") if k.strip()) if m else ()


def hour_ttl_ddl(show_create: str, new_name: str, ttl_h: int = p9.TTL_H) -> str:
    """SHOW CREATE TABLE text -> the same table under new_name, PARTITION BY HOUR TTL <ttl_h> HOURS WAL."""
    ddl = show_create.strip().rstrip(";").strip()
    if not _NAME.search(ddl):
        raise ValueError("unexpected SHOW CREATE TABLE output: " + ddl[:80])
    if not re.search(r"\)\s*timestamp\s*\(", ddl, re.IGNORECASE):
        raise ValueError("table has no designated timestamp")
    ddl = _NAME.sub(lambda m: "CREATE TABLE '" + new_name + "' (", ddl, count=1)
    clause = "PARTITION BY HOUR TTL " + str(int(ttl_h)) + " HOURS WAL"
    if _PART.search(ddl):
        ddl = _PART.sub(clause, ddl, count=1)
    else:
        ddl = re.sub(r"(\)\s*timestamp\s*\(\s*\w+\s*\))", r"\1 " + clause, ddl, count=1, flags=re.IGNORECASE)
    return ddl


class Abort(RuntimeError):
    """A precondition or a verification failed; nothing was renamed."""


class AlreadyDone(Abort):
    """The table already has the target shape (exit 0, so a loop over all tables can be re-run)."""


class Recreate:
    def __init__(self, db, table, ttl_h=p9.TTL_H, out=print, now=p9.utcnow, wait=p9.wait_applied,
                 unit_active=p9.unit_active, lock=p9.held_lock, writer_check=True, lock_wait_s=900.0, lock_file=None):
        self.db, self.t, self.ttl_h, self.out, self.now, self.wait = db, table, ttl_h, out, now, wait
        self.unit_active, self.lock, self.writer_check, self.lock_wait_s = unit_active, lock, writer_check, lock_wait_s
        self.lock_file = lock_file
        self.staging = table + p9.STAGING_SUFFIX
        self.old = table + p9.OLD_SUFFIX
        self.report = dict(table=table, staging=self.staging, old=self.old, dry_run=bool(db.dry_run), sql=[])

    # -- helpers -------------------------------------------------------------------------------------------------
    def ddl(self, sql, quiet=False):
        self.report["sql"].append(sql)
        if self.db.dry_run:
            if not quiet:
                self.out("  would run: " + (sql if len(sql) < 600 else sql[:600] + " ..."))
            return None
        return self.db.ddl(sql)

    def columns(self, table):
        return [r[0] for r in self.db.q(f"SHOW COLUMNS FROM {table}")]

    def cutoff(self):
        """First hour the TTL keeps right now."""
        return p9.floor_unit(self.now() - timedelta(hours=self.ttl_h), "HOUR")

    def hourly(self, table, lo):
        return p9.qdb_buckets(self.db, table, lo, self.now() + FAR, "hour")

    def copy_hours(self, hour_list, cols):
        names = ", ".join(cols)
        for i, h in enumerate(hour_list):
            self.ddl(f"INSERT INTO {self.staging} ({names}) SELECT {names} FROM {self.t} "
                     f"WHERE ts >= '{p9.iso(h)}' AND ts < '{p9.iso(h + timedelta(hours=1))}'", quiet=i > 0)
            if not self.db.dry_run:
                self.out(f"  copied hour {h:%Y-%m-%dT%H} ({i + 1}/{len(hour_list)})")
        if self.db.dry_run and len(hour_list) > 1:
            self.out(f"  ... and {len(hour_list) - 1} more hourly INSERT ... SELECT (one per hour up to "
                     f"{hour_list[-1]:%Y-%m-%dT%H})")

    def writer_guard(self):
        """Context that guarantees nothing writes the table: a held flock (at_*), or a stopped unit."""
        kind, name = p9.writer_of(self.t)
        if kind == "lock" and self.lock_file:
            name = self.lock_file
        self.report["writer"] = dict(kind=kind, name=name)
        if kind == "lock":
            if self.db.dry_run:
                self.out(f"  would hold {name} (the cron skips its run while held)")
                return nullcontext()
            self.out(f"  holding {name}")
            return self.lock(name, self.lock_wait_s)
        if kind == "unit" and self.writer_check:
            active = self.unit_active(name)
            self.report["writer"]["active"] = active
            if active:
                msg = f"{name} is running: stop it first (sudo systemctl stop {name}), then re-run this step"
                if self.db.dry_run:
                    self.out("  precondition (for the real run): " + msg)
                else:
                    raise Abort(msg)
        return nullcontext()

    # -- steps ---------------------------------------------------------------------------------------------------
    def preflight(self, step):
        info = p9.table_info(self.db, self.t)
        if info is None:
            raise Abort(f"table {self.t} does not exist")
        self.report["before"] = info
        staged = p9.table_info(self.db, self.staging)
        if p9.is_hour_ttl(info, self.ttl_h) and staged is None:
            raise AlreadyDone(f"{self.t} is already PARTITION BY HOUR TTL {self.ttl_h} HOURS WAL: nothing to do")
        if p9.table_info(self.db, self.old) is not None:
            raise Abort(f"{self.old} exists: drop it first (python -m dataplane.qdb_retention --drop-table {self.old})")
        if step in ("copy", "all") and staged is not None:
            raise Abort(f"{self.staging} exists from an earlier run: run --step swap, or drop it "
                        f"(python -m dataplane.qdb_retention --drop-table {self.staging}) and start again")
        if step == "swap" and staged is None and not self.db.dry_run:
            raise Abort(f"{self.staging} does not exist: run --step copy first")
        if step == "copy" and not info["dedup"]:
            raise Abort(f"{self.t} has no DEDUP keys, so hours cannot be re-copied safely: use --step all "
                        f"with the writer stopped")
        return info

    def copy(self):
        show = self.db.q(f"SHOW CREATE TABLE {self.t}")[0][0]
        ddl = hour_ttl_ddl(show, self.staging, self.ttl_h)
        self.report["ddl"] = ddl
        self.report["dedup_keys"] = list(dedup_keys(show))
        c = self.cutoff()
        counts = self.hourly(self.t, c)
        self.report["cutoff"] = p9.iso(c)
        self.report["copy_rows"] = sum(counts.values())
        self.report["copy_hours"] = len(counts)
        self.out(f"{self.t}: copy {sum(counts.values())} rows in {len(counts)} hour(s) from {p9.iso(c)} into "
                 f"{self.staging} (DEDUP keys {', '.join(self.report['dedup_keys']) or 'none'})")
        self.ddl(ddl)
        cols = self.columns(self.t)
        if not self.db.dry_run:
            got = self.columns(self.staging)
            if got != cols:
                raise Abort(f"{self.staging} columns differ from {self.t}: {got} vs {cols}")
            new_show = self.db.q(f"SHOW CREATE TABLE {self.staging}")[0][0]
            if dedup_keys(new_show) != dedup_keys(show):
                raise Abort(f"DEDUP keys differ: {dedup_keys(new_show)} vs {dedup_keys(show)}")
        self.copy_hours(sorted(counts), cols)
        if not self.db.dry_run:
            self.wait(self.db, self.staging)
        return counts

    def compare(self):
        """(old hourly, new hourly, differing hours) over the hours the TTL keeps now."""
        v = self.cutoff()
        old = self.hourly(self.t, v)
        new = self.hourly(self.staging, v)
        diff = sorted(h for h in set(old) | set(new) if old.get(h, 0) != new.get(h, 0))
        return old, new, diff

    def swap(self, dedup):
        staged = p9.table_info(self.db, self.staging) is not None
        if not self.db.dry_run:
            self.wait(self.db, self.t)              # every row the writer committed is applied before counting
        if staged:
            old, new, diff = self.compare()
            if diff:
                more = [h for h in diff if new.get(h, 0) > old.get(h, 0)]
                if more:
                    raise Abort(f"{self.staging} has MORE rows than {self.t} in {[p9.iso(h) for h in more[:5]]}")
                self.out(f"{self.t}: {len(diff)} hour(s) changed since the copy (rows that arrived later): "
                         + ", ".join(f"{h:%m-%dT%H} {old.get(h, 0)}/{new.get(h, 0)}" for h in diff[:8]))
                if not dedup:
                    raise Abort(f"{self.t} has no DEDUP keys: cannot re-copy hours; run --step all with the writer "
                                f"stopped")
                self.copy_hours(diff, self.columns(self.t))
                if not self.db.dry_run:
                    self.wait(self.db, self.staging)
                    old, new, diff = self.compare()
            if diff and not self.db.dry_run:
                raise Abort(f"hourly counts still differ after the re-copy: "
                            + ", ".join(f"{h:%m-%dT%H} {old.get(h, 0)}/{new.get(h, 0)}" for h in diff[:8]))
            self.report["verify"] = dict(hours=len(old), rows_old=sum(old.values()), rows_new=sum(new.values()))
            self.out(f"{self.t}: verified {len(old)} hour(s), {sum(old.values())} rows {self.t} = "
                     f"{sum(new.values())} rows {self.staging}")
        else:
            self.out(f"  ({self.staging} not created in a dry run: the count comparison runs in the real run)")
        self.ddl(f"RENAME TABLE '{self.t}' TO '{self.old}'")
        try:
            self.ddl(f"RENAME TABLE '{self.staging}' TO '{self.t}'")
        except Exception as e:
            self.out(f"second rename failed ({e}): undoing the first")
            self.ddl(f"RENAME TABLE '{self.old}' TO '{self.t}'")
            raise Abort(f"rename of {self.staging} failed: {e}") from None
        if not self.db.dry_run:
            after = p9.table_info(self.db, self.t)
            self.report["after"] = after
            if not p9.is_hour_ttl(after, self.ttl_h):
                raise Abort(f"{self.t} after the swap is {after} (expected HOUR TTL {self.ttl_h} WAL)")
            self.out(f"{self.t}: swapped; now PARTITION BY HOUR TTL {self.ttl_h} HOURS WAL; old rows in {self.old} "
                     f"(drop after the Fabric check: python -m dataplane.qdb_retention --drop-table {self.old})")

    def run(self, step):
        info = self.preflight(step)
        guard = self.writer_guard() if step in ("swap", "all") else nullcontext()
        with guard:
            if step in ("copy", "all"):
                self.copy()
            if step in ("swap", "all"):
                self.swap(info["dedup"])
        kind, name = p9.writer_of(self.t)
        if step in ("swap", "all") and kind == "unit" and not self.db.dry_run:
            self.out(f"NEXT: sudo systemctl start {name}   (it resumes from its JetStream cursor)")
        self.report["status"] = "dry_run" if self.db.dry_run else "done"
        return self.report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dataplane.qdb_recreate", description=__doc__.split("\n\n")[0])
    ap.add_argument("--table", required=True)
    ap.add_argument("--step", choices=("all", "copy", "swap"), default="all")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ttl-h", type=int, default=p9.TTL_H)
    ap.add_argument("--no-writer-check", action="store_true",
                    help="skip the systemctl is-active check (only when the writer is stopped some other way; also used "
                         "to rehearse against a scratch QuestDB while the real writer runs)")
    ap.add_argument("--lock-file", help="REHEARSAL ONLY: hold this flock file instead of the trade-warehouse cron's "
                    "(a scratch QuestDB must not make the production cron skip a run)")
    ap.add_argument("--lock-wait-s", type=float, default=900.0, help="at_*: how long to wait for a running sync")
    ap.add_argument("--questdb", default=os.environ.get("QUESTDB_HTTP", "http://127.0.0.1:9000"),
                    help="QuestDB HTTP base (env QUESTDB_HTTP, as qdb_retention and check_p9)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.ttl_h != p9.TTL_H:
        print(f"note: --ttl-h {a.ttl_h} differs from D8 ({p9.TTL_H})", file=sys.stderr)
    out = (lambda *_: None) if a.json else (lambda s: print(s, flush=True))
    db = p9.Admin(a.questdb, dry_run=a.dry_run, log=out)
    table = p9.parse_tables(a.table)[0]
    r = Recreate(db, table, a.ttl_h, out, writer_check=not a.no_writer_check, lock_wait_s=a.lock_wait_s,
                 lock_file=a.lock_file)
    try:
        rep = r.run(a.step)
        rc = 0
    except AlreadyDone as e:
        r.report.update(status="already_done", reason=str(e))
        out(str(e))
        rep, rc = r.report, 0
    except Abort as e:
        r.report.update(status="aborted", reason=str(e))
        out(f"ABORTED: {e}")
        rep, rc = r.report, 1
    except Exception as e:                          # noqa: BLE001
        r.report.update(status="failed", reason=f"{type(e).__name__}: {e}")
        print(f"qdb_recreate failed: {e!r}", file=sys.stderr)
        rep, rc = r.report, 2
    if a.json:
        print(json.dumps(rep, default=str))
    return rc


if __name__ == "__main__":
    sys.exit(main())
