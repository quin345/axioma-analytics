"""Shared pieces of phase P9 (docs/DATA_PLATFORM.md sections 3.3, 10, 11 D8): QuestDB becomes a <= 48 h hot store.

Used by qdb_retention (wall-clock backstop), qdb_recreate (one table -> PARTITION BY HOUR TTL 47 HOURS WAL) and
check_p9 (gate). Nothing here runs on import; every mutating statement goes through Admin.ddl, which a dry run
refuses.

Retention rule (D8, horizon 48 h by the owner decision of 2026-11-21; was 24 h). A partition may go once it ENDS at
or before now - KEEP_H (47 h), i.e. it holds no row younger than 47 h. The drop is "ALTER TABLE t DROP PARTITION WHERE ts < X" with X = that boundary aligned to the
table's partition unit, so the statement removes exactly the rows with ts < X (QuestDB compares X with the
partition start, U5; an aligned X never cuts a partition). For HOUR partitions X = floor_hour(now - 47 h): the same
partitions as "ts < dateadd('h', -48, now())". Readers that rely on "QuestDB holds the last 47 h completely"
(webapp QUESTDB_HORIZON_HOURS, the bot warm-ups, research AUTO_FABRIC_AGE) therefore never lose a row they may ask for. On a coarser
partitioning (DAY, MONTH: tables not recreated yet) the same rule simply keeps more.

Fabric coverage (the interlock): before a partition is dropped its rows must be in Fabric. COVERAGE names the
Fabric table per QuestDB table; for every bucket (hour; day for the big historical tables) count(Fabric) must be
at least count(QuestDB). Equality is the normal case; Fabric may hold more (rows QuestDB already evicted, the dump).
"""
from __future__ import annotations

import fcntl
import os
import re
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

# SINGLE SOURCE OF TRUTH of the QuestDB hot-store horizon. Components that cannot import dataplane (binance_collector,
# the bot venv, research.common.fabric, webapp) keep their own constant that points here; the P9 gate and the
# tests compare them.
QDB_RETENTION_HOURS = 48     # QuestDB holds at most this much (age < 48 h: TTL + the backstop's partition rounding)
TTL_H = QDB_RETENTION_HOURS - 1   # PARTITION BY HOUR TTL 47 HOURS: the TTL drops a partition once it ends 47 h ago
KEEP_H = TTL_H               # D8: every row younger than 47 h stays; whole partitions go after that
WRITER_UNIT = "dataplane-qdb-writer"
BN_WRITER_UNIT = "dataplane-bn-writer"        # Rust MD_BINANCE writer (rust/bn-qdb-writer) since 2026-11-23
CT_WRITER_UNIT = "dataplane-ct-writer.service"   # Rust cTrader writer: writes ct_depth and ct_spot since 2026-11-24
TW_LOCK = "/run/lock/axioma-trade-warehouse.lock"     # the trade-warehouse cron's flock (deploy/axioma-trade-warehouse.cron)

AT_TABLES = ("at_run", "at_signal", "at_order", "at_fill", "at_trade", "at_risk_event", "at_transition",
             "at_bar", "at_schema_version")
BN_TABLES = ("bn_book_ticker", "bn_agg_trade", "bn_depth_snapshot", "bn_book_l5", "bn_mark_price",
             "bn_collector_event",
             # bn-collector only (2026-11-28; created HOUR TTL 47 by the bn-qdb-writer, rows.questdb.BN_EXTRA_DDL).
             # Their Fabric tables are planned, not created yet: until they exist the backstop refuses (exit 1) any
             # partition of these that the TTL has not already evicted, it never drops them uncovered.
             "bn_force_order", "bn_trading_session", "bn_book_l20")
CT_TABLES = ("ct_depth", "ct_spot")              # P5 (created HOUR TTL 47 by the writer, rows.questdb.DDL)
DP_TABLES = ("dp_gap", "dp_visibility", "dp_writer_event")

# QuestDB table -> Fabric "schema.table" holding its rows permanently, or None (no copy needed: writer metrics).
COVERAGE = dict([(t, "market." + t) for t in BN_TABLES + CT_TABLES]
                + [(t, "trading." + t) for t in AT_TABLES]
                + [(t, None) for t in DP_TABLES])
# Tables that leave QuestDB in P9 (dropped whole after tools.fabric_sink verify) and the retired types nothing
# writes any more. Never in the retention list; qdb_retention --drop-table checks their coverage first.
FABRIC_ONLY = {"ct_tick": "market.ct_tick", "ct_backfill_log": "market.ct_backfill_log"}
LEGACY = {"bn_depth_update": "market.bn_depth_update", "bn_book_l2": "market.bn_book_l2"}
# the backstop's default list (env QDB_RETENTION_TABLES or --tables override it); absent tables are skipped
RETENTION_TABLES = BN_TABLES + CT_TABLES + AT_TABLES + DP_TABLES
STAGING_SUFFIX = "_p9new"
ROLLBACK_SUFFIX = "_p9bad"         # the new table parked by a rollback (DEPLOY (P9), Rollback)
OLD_SUFFIX = "_old"


def writer_of(table: str) -> tuple:
    """Who writes the table: ('unit', systemd unit) to stop for a swap, ('lock', path) to hold, or ('none', '')."""
    if table in AT_TABLES:
        return "lock", TW_LOCK
    if table in BN_TABLES and table != "bn_collector_event":   # bn_collector_event comes from OPS (Python writer)
        return "unit", BN_WRITER_UNIT
    if table in CT_TABLES:
        return "unit", CT_WRITER_UNIT
    if table in BN_TABLES + DP_TABLES:   # dp_* are also written by the bn writer: stop both for a dp_* swap
        return "unit", WRITER_UNIT
    return "none", ""


def coverage_of(table: str, overrides: Optional[dict] = None) -> Optional[str]:
    """Fabric table for a QuestDB table (None = no copy needed); KeyError for an unknown table (never a silent
    'no check'). <t>_old, <t>_v2 and <t>_p9new map to the Fabric table of <t>."""
    if overrides and table in overrides:
        return overrides[table]
    for m in (COVERAGE, FABRIC_ONLY, LEGACY):
        if table in m:
            return m[table]
    base = re.sub(r"(_old|_v2|_p9new|_p9bad)$", "", table)
    if base != table:
        return coverage_of(base, overrides)
    raise KeyError(table)


def parse_coverage_overrides(text: str) -> dict:
    """'dp_gap=none,at_run=trading.at_run' -> dict(dp_gap=None, at_run='trading.at_run')."""
    out = {}
    for item in (text or "").split(","):
        item = item.strip()
        if not item:
            continue
        t, _, v = item.partition("=")
        t, v = t.strip(), v.strip()
        if not t or not v or (v.lower() != "none" and not re.fullmatch(r"\w+\.\w+", v)):
            raise SystemExit(f"coverage override: expected table=schema.table|none, got {item!r}")
        out[t] = None if v.lower() == "none" else v
    return out


def parse_tables(text) -> tuple:
    out = tuple(t.strip() for t in (text or "").split(",") if t.strip())
    bad = [t for t in out if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t)]
    if bad:
        raise SystemExit(f"not a table name: {bad}")
    return out


# --- time ---------------------------------------------------------------------------------------------------------

UNITS = ("HOUR", "DAY", "WEEK", "MONTH", "YEAR")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def floor_unit(t: datetime, unit: str) -> datetime:
    u = unit.upper()
    if u == "HOUR":
        return t.replace(minute=0, second=0, microsecond=0)
    d = t.replace(hour=0, minute=0, second=0, microsecond=0)
    if u == "DAY":
        return d
    if u == "WEEK":
        return d - timedelta(days=d.weekday())
    if u == "MONTH":
        return d.replace(day=1)
    if u == "YEAR":
        return d.replace(month=1, day=1)
    raise ValueError(f"partition unit {unit!r} has no boundaries")


def retention_cutoff(now: datetime, unit: str, keep_h: float = KEEP_H) -> datetime:
    """X: every partition that starts before X ends at or before now - keep_h (holds no row younger than keep_h)."""
    return floor_unit(now - timedelta(hours=keep_h), unit)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def parse_qts(text) -> Optional[datetime]:
    """QuestDB ISO text -> naive UTC datetime (None stays None)."""
    if text is None:
        return None
    if isinstance(text, datetime):
        return text.replace(tzinfo=None)
    s = str(text).strip().rstrip("Z")
    if "." in s:
        head, frac = s.split(".", 1)
        s = head + "." + (frac + "000000")[:6]
    return datetime.fromisoformat(s)


def hours(lo: datetime, hi: datetime):
    """Hour starts h with floor_hour(lo) <= h < hi."""
    h = floor_unit(lo, "HOUR")
    while h < hi:
        yield h
        h += timedelta(hours=1)


# --- QuestDB ------------------------------------------------------------------------------------------------------

class DryRun(RuntimeError):
    """A mutating statement was reached in a dry run (carries the SQL)."""


class Admin:
    """QuestDB over HTTP /exec. q() reads; ddl() mutates and raises DryRun when dry_run is set. Every mutating
    statement is logged before it is sent and kept in .executed."""

    def __init__(self, base="http://127.0.0.1:9000", dry_run=False, log=print, timeout=900, session=None):
        import requests
        self.base, self.dry_run, self.log, self.timeout = base.rstrip("/"), dry_run, log, timeout
        self.s = session or requests.Session()
        self.executed = []

    def _exec(self, sql):
        r = self.s.get(self.base + "/exec", params={"query": sql}, timeout=self.timeout)
        try:
            body = r.json()
        except ValueError:
            raise RuntimeError(f"QuestDB HTTP {r.status_code}: {r.text[:200]} :: {sql[:200]}") from None
        if "error" in body:
            raise RuntimeError(f"QuestDB: {body['error']} :: {sql[:300]}")
        return body

    def q(self, sql):
        return self._exec(sql).get("dataset", [])

    def ddl(self, sql):
        if self.dry_run:
            raise DryRun(sql)
        self.log("  exec: " + sql)
        self.executed.append(sql)
        return self._exec(sql)


def table_info(db, table) -> Optional[dict]:
    """tables() row as a dict, None when the table does not exist."""
    rows = db.q("SELECT table_name, partitionBy, ttlValue, ttlUnit, walEnabled, dedup, designatedTimestamp "
                f"FROM tables() WHERE table_name = '{table}'")
    if not rows:
        return None
    n, p, tv, tu, wal, dedup, dts = rows[0]
    return dict(name=n, partition=str(p).upper(), ttl_value=int(tv or 0), ttl_unit=str(tu or "").upper(),
                wal=bool(wal), dedup=bool(dedup), ts=dts or "ts")


def is_hour_ttl(info: Optional[dict], ttl_h: int = TTL_H) -> bool:
    return bool(info) and info["partition"] == "HOUR" and info["ttl_value"] == ttl_h \
        and info["ttl_unit"].startswith("HOUR") and info["wal"]


def partitions(db, table) -> list:
    """table_partitions() rows; split partitions are listed separately, 'start' is the logical partition start."""
    rows = db.q(f"SELECT partitionBy, name, minTimestamp, maxTimestamp, numRows FROM table_partitions('{table}')")
    out = []
    for unit, name, a, b, n in rows:
        a, b = parse_qts(a), parse_qts(b)
        u = str(unit).upper()
        start = floor_unit(a, u) if a is not None and u in UNITS else None
        out.append(dict(name=name, unit=u, min=a, max=b, rows=int(n or 0), start=start))
    return out


def oldest(parts: list) -> Optional[datetime]:
    """Start of the oldest partition holding rows (None: empty table)."""
    starts = [p["start"] for p in parts if p["rows"] and p["start"] is not None]
    return min(starts) if starts else None


def wal_state(db, table) -> Optional[dict]:
    rows = db.q(f"SELECT suspended, writerTxn, sequencerTxn, errorMessage FROM wal_tables() WHERE name = '{table}'")
    if not rows:
        return None
    s, w, q, err = rows[0]
    return dict(suspended=bool(s), writer_txn=int(w or 0), seq_txn=int(q or 0), error=err or "")


def wait_applied(db, table, timeout_s=600.0, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Wait until every committed WAL transaction of the table is applied; raises if suspended or on timeout."""
    end = clock() + timeout_s
    while True:
        st = wal_state(db, table)
        if st is None:                       # not a WAL table: writes are applied synchronously
            return {}
        if st["suspended"]:
            raise RuntimeError(f"{table}: WAL suspended ({st['error'][:200]})")
        if st["writer_txn"] >= st["seq_txn"]:
            return st
        if clock() > end:
            raise RuntimeError(f"{table}: WAL not applied after {timeout_s:.0f}s ({st})")
        sleep(0.5)


def qdb_buckets(db, table, lo: datetime, hi: datetime, unit="hour") -> dict:
    """bucket start -> count for lo <= ts < hi (calendar-aligned buckets; empty buckets left out)."""
    by = dict(hour="1h", day="1d", minute="1m")[unit]
    rows = db.q(f"SELECT ts, count() FROM {table} WHERE ts >= '{iso(lo)}' AND ts < '{iso(hi)}' "
                f"SAMPLE BY {by} ALIGN TO CALENDAR")
    return dict((parse_qts(r[0]), int(r[1])) for r in rows if r[1])


# --- Fabric -------------------------------------------------------------------------------------------------------

def fabric_lit(t: datetime) -> str:
    return "CAST('" + t.strftime("%Y-%m-%dT%H:%M:%S.%f") + "' AS datetime2(6))"


def fabric_buckets(fab, fabric_table: str, lo: datetime, hi: datetime, unit="hour") -> dict:
    base = "CAST('19700101' AS datetime2(6))"
    b = f"DATEADD({unit}, DATEDIFF({unit}, {base}, ts), {base})"
    rows = fab.query(f"SELECT {b} AS h, COUNT_BIG(*) FROM {fabric_table} "
                     f"WHERE ts >= {fabric_lit(lo)} AND ts < {fabric_lit(hi)} GROUP BY {b}")
    return dict((r[0].replace(tzinfo=None, microsecond=0), int(r[1])) for r in rows)


@dataclass
class Coverage:
    table: str
    fabric_table: Optional[str]
    lo: Optional[datetime]
    hi: Optional[datetime]
    unit: str = "hour"
    rows_questdb: int = 0
    rows_fabric: int = 0
    buckets: int = 0
    short: list = field(default_factory=list)      # [(bucket, questdb, fabric)] where Fabric has fewer rows
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.short

    def as_dict(self) -> dict:
        return dict(fabric_table=self.fabric_table, lo=self.lo and iso(self.lo), hi=self.hi and iso(self.hi),
                    unit=self.unit, rows_questdb=self.rows_questdb, rows_fabric=self.rows_fabric,
                    buckets=self.buckets, short=[(iso(k), a, b) for k, a, b in self.short[:20]],
                    error=self.error, ok=self.ok)

    def summary(self) -> str:
        if self.fabric_table is None:
            return "no Fabric copy needed"
        if self.error:
            return "Fabric check FAILED: " + self.error
        head = (f"{self.fabric_table}: {self.buckets} {self.unit}(s), questdb {self.rows_questdb} rows, fabric "
                f"{self.rows_fabric} rows")
        if not self.short:
            return head + " -> covered"
        ex = ", ".join(f"{k:%Y-%m-%dT%H:%M} q={a} f={b}" for k, a, b in self.short[:5])
        return f"{head} -> NOT covered in {len(self.short)} {self.unit}(s): {ex}"


def check_coverage(db, fab, table, fabric_table, lo, hi, unit="hour") -> Coverage:
    """Every QuestDB bucket of the table in [lo, hi) must have at least as many rows in Fabric."""
    cov = Coverage(table, fabric_table, lo, hi, unit)
    if fabric_table is None or lo is None or hi is None or lo >= hi:
        return cov
    try:
        q = qdb_buckets(db, table, lo, hi, unit)
        if not q:
            return cov
        if fab is None:
            raise RuntimeError("no Fabric connection")
        f = fabric_buckets(fab, fabric_table, lo, hi, unit)
    except Exception as e:                       # noqa: BLE001 - reported; the table is then not touched
        cov.error = f"{type(e).__name__}: {str(e)[:300]}"
        return cov
    cov.buckets = len(q)
    cov.rows_questdb = sum(q.values())
    cov.rows_fabric = sum(f.get(k, 0) for k in q)
    cov.short = [(k, n, f.get(k, 0)) for k, n in sorted(q.items()) if f.get(k, 0) < n]
    return cov


def open_fabric(log=lambda *_: None):
    """Fabric SQL with the repo service principal (.env parsed in-process by tools.fabric_sink.config)."""
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    return Fabric(load_config(), log=log)


# --- writers ------------------------------------------------------------------------------------------------------

def unit_active(unit: str, run=subprocess.run) -> bool:
    """True unless systemd says the unit is inactive/failed (cannot tell = assume it may write)."""
    try:
        r = run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    return r.stdout.strip() not in ("inactive", "failed", "unknown")


@contextmanager
def held_lock(path: str, wait_s: float = 600.0, sleep=time.sleep, clock=time.monotonic):
    """flock(LOCK_EX) on path, the lock 'flock -n' takes in the cron line, waiting up to wait_s for a run to end.
    While held, the cron's sync is skipped (flock -n exits at once) and simply runs 5 minutes later."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        end = clock() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if clock() > end:
                    raise RuntimeError(f"lock {path} still held after {wait_s:.0f}s")
                sleep(1.0)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
