"""Sources: QuestDB tables, the SQLite record store. Each yields Slices and Arrow tables that already
match the target columns (naive-UTC timestamps), and the per-day statistics `verify` compares."""
from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Optional

import pyarrow as pa
import pyarrow.compute as pc

from .model import (DAY, HOUR, DayStat, Slice, analyze_text, floor_day, floor_hour, floor_month, iso,
                    next_month, parse_ts)
from .questdb import QuestDB
from .schema import Col, arrow_schema

MAX_SLICE_ROWS = 3_000_000          # a day with more rows than this is loaded in hourly slices


def naive_ts(tb: pa.Table) -> pa.Table:
    """tz-aware timestamp columns -> naive (the stored value is already UTC)."""
    for i, f in enumerate(tb.schema):
        if pa.types.is_timestamp(f.type) and f.type.tz is not None:
            tb = tb.set_column(i, f.name, tb.column(i).cast(pa.timestamp(f.type.unit)))
    return tb


class Source:
    target: str = ""            # 'schema.table'
    description: str = ""
    source_label: str = ""
    time_col: Optional[str] = None
    sum_col: Optional[str] = None
    group_cols: tuple = ()      # extra GROUP BY columns for verify (archive: symbol, kind)
    pk: tuple = ()              # PRIMARY KEY columns of the target (empty = heap)
    never_shrink: bool = False  # loader: never replace a slice with fewer rows than the target holds

    def exists(self) -> bool:
        return True

    def describe(self) -> list[Col]: ...
    def plan(self, until: dt.datetime) -> list[Slice]: ...
    def fetch(self, sl: Slice) -> pa.Table: ...
    def expected(self, until: Optional[dt.datetime]) -> dict: ...      # {(group..., day|None): DayStat}


class QuestSource(Source):
    # QuestDB is a 48 h hot store after P9 (TTL + qdb_retention): a slice that shrank was evicted, not deleted at
    # the source, so the Fabric copy is the only one left and must never be replaced by fewer rows.
    never_shrink = True

    def exists(self) -> bool:
        """False once the table left QuestDB (ct_tick, ct_backfill_log after P9): Fabric-only, nothing to load."""
        return bool(self.q.rows(f"select table_name from tables() where table_name = '{self.table}'"))

    def __init__(self, qdb: QuestDB, table: str, schema: str, gran: str = "day", description: str = ""):
        self.q, self.table, self.gran = qdb, table, gran
        self.schema = schema
        self.target = f"{schema}.{table}"
        self.time_col = "ts"
        self.source_label = f"questdb:{table}"
        self.description = description or f"QuestDB {table}"
        self._cols = None

    # -- schema ----------------------------------------------------------------------------------
    def describe(self) -> list[Col]:
        if self._cols is not None:
            return self._cols
        raw = self.q.columns(self.table)
        n = self.q.scalar(f"select count() from {self.table}") or 0
        cols = []
        for name, qt in raw:
            qt = qt.upper()
            if qt in ("SYMBOL", "STRING", "VARCHAR", "CHAR"):
                if qt == "SYMBOL" or n > 3_000_000:
                    vals = pa.array([r[0] for r in self.q.rows(f"select distinct {name} from {self.table}")
                                     if r[0] is not None], pa.string())
                else:
                    vals = pa.chunked_array([b.column(0) for b in self.q.export_batches(
                        f"select {name} from {self.table}", pa.schema([(name, pa.string())]))],
                        type=pa.string())
                ml, uni = analyze_text(vals)
                cols.append(Col(name, qt if qt != "CHAR" else "STRING", ml, uni))
            else:
                cols.append(Col(name, qt))
        self._cols = cols
        sc = next((c.name for c in cols if c.qtype == "DOUBLE"), None)
        self.sum_col = self.sum_col or sc
        self.pk = self._dedup_keys()
        return cols

    def _dedup_keys(self) -> tuple:
        """The QuestDB DEDUP UPSERT KEYS (unique per row by construction), () if the table has none."""
        import re
        ddl = self.q.rows(f"show create table {self.table}")[0][0]
        m = re.search(r"UPSERT KEYS\((.*?)\)", ddl)
        return tuple(x.strip() for x in m.group(1).split(",")) if m else ()

    # -- planning --------------------------------------------------------------------------------
    def _counts(self, unit: str, lo, hi) -> list:
        return self.q.rows(f"select date_trunc('{unit}', ts) p, count() n from {self.table} "
                           f"where ts >= '{iso(lo)}' and ts < '{iso(hi)}' group by p order by p")

    def plan(self, until: dt.datetime) -> list[Slice]:
        out = []
        t = self.target
        epoch = dt.datetime(1969, 12, 31)
        if self.gran == "month":
            for p, n in self._counts("month", epoch, until):
                lo = parse_ts(p)
                out.append(Slice(t, lo, min(next_month(lo), until), rows_source=n))
            return out
        last_day = floor_day(until)
        for p, n in self._counts("day", epoch, until):
            lo = parse_ts(p)
            full = lo + DAY <= until
            if full and n <= MAX_SLICE_ROWS:
                out.append(Slice(t, lo, lo + DAY, rows_source=n))
                continue
            for hp, hn in self._counts("hour", lo, min(lo + DAY, until)):     # big day or partial last day
                h = parse_ts(hp)
                out.append(Slice(t, h, min(h + HOUR, until), rows_source=hn))
        return out

    # -- data ------------------------------------------------------------------------------------
    def fetch(self, sl: Slice) -> pa.Table:
        cols = self.describe()
        sch = arrow_schema(cols)
        names = ", ".join(c.name for c in cols)
        sql = f"select {names} from {self.table} where ts >= '{iso(sl.lo)}' and ts < '{iso(sl.hi)}'"
        tb = pa.Table.from_batches(list(self.q.export_batches(sql, sch)), schema=sch)
        return naive_ts(tb)

    def expected(self, until):
        self.describe()
        s = f", sum({self.sum_col}) s" if self.sum_col else ", 0 s"
        w = f" where ts < '{iso(until)}'" if until else ""
        rows = self.q.rows(f"select date_trunc('day', ts) d, count() n, min(ts) a, max(ts) b{s} "
                           f"from {self.table}{w} group by d order by d")
        return {(parse_ts(d).date(),): DayStat(n, parse_ts(a), parse_ts(b), s_)
                for d, n, a, b, s_ in rows}


# --- SQLite record store -----------------------------------------------------------------------

class SqliteSource(Source):
    """A whole SQLite table loaded as one snapshot slice (small tables, mutable rows: replaced each run)."""

    def __init__(self, path: str, table: str, schema: str = "bars", time_col: Optional[str] = None,
                 description: str = "", pk: tuple = ()):
        self.path, self.table = path, table
        self.target = f"{schema}.{table}"
        self.time_col = time_col            # text column, only used for min/max in meta.datasets
        self.source_label = f"sqlite:{table}"
        self.description = description or f"SQLite {table}"
        self._cols = None
        self.pk = tuple(pk)

    def _conn(self):
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)

    def describe(self) -> list[Col]:
        if self._cols is not None:
            return self._cols
        c = self._conn()
        try:
            info = c.execute(f'PRAGMA table_info("{self.table}")').fetchall()
            cols = []
            for _, name, decl, notnull, _, _ in info:
                d = (decl or "").upper()
                if "INT" in d:
                    cols.append(Col(name, "LONG"))
                elif any(k in d for k in ("REAL", "FLOA", "DOUB")):
                    cols.append(Col(name, "DOUBLE"))
                else:
                    vals = [r[0] for r in c.execute(f'SELECT "{name}" FROM "{self.table}"') if r[0] is not None]
                    ml, uni = analyze_text(pa.array([str(v) for v in vals], pa.string()))
                    cols.append(Col(name, "STRING", ml, uni))
        finally:
            c.close()
        self._cols = cols
        self.sum_col = next((c.name for c in cols if c.qtype == "DOUBLE"), None)
        return cols

    def plan(self, until):
        c = self._conn()
        try:
            n = c.execute(f'SELECT COUNT(*) FROM "{self.table}"').fetchone()[0]
        finally:
            c.close()
        return [Slice(self.target, None, None, rows_source=n)] if n else []

    def fetch(self, sl):
        cols = self.describe()
        c = self._conn()
        try:
            cur = c.execute(f'SELECT {", ".join(chr(34) + x.name + chr(34) for x in cols)} FROM "{self.table}"')
            rows = cur.fetchall()
        finally:
            c.close()
        arrs = []
        for i, col in enumerate(cols):
            vals = [r[i] for r in rows]
            if col.is_text:
                vals = [None if v is None else str(v) for v in vals]
            arrs.append(pa.array(vals, col.arrow_type()))
        return pa.Table.from_arrays(arrs, schema=arrow_schema(cols))

    def expected(self, until):
        cols = self.describe()
        s = f', SUM("{self.sum_col}")' if self.sum_col else ", 0"
        c = self._conn()
        try:
            n, total = c.execute(f'SELECT COUNT(*){s} FROM "{self.table}"').fetchone()
            tmin = tmax = None
            if self.time_col:
                tmin, tmax = c.execute(f'SELECT MIN("{self.time_col}"), MAX("{self.time_col}") '
                                       f'FROM "{self.table}"').fetchone()
        finally:
            c.close()
        return {(None,): DayStat(n, tmin, tmax, total)}
