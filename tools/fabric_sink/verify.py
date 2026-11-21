"""Row-for-row verification: per table and per day, source vs Fabric (count, min/max time, sum of the
table's first float column). Returns a list of results; the CLI prints them and exits non-zero on any
mismatch."""
from __future__ import annotations

import dataclasses
import datetime as dt

from .db import Fabric
from .loader import lit
from .model import DayStat, close
from .schema import qident, qname


@dataclasses.dataclass
class Result:
    target: str
    src_rows: int = 0
    tgt_rows: int = 0
    days: int = 0
    problems: list = dataclasses.field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def target_stats(fab: Fabric, src, until, table: str | None = None) -> dict:
    sch, tab = (table or src.target).split(".")
    tc, sc = src.time_col, src.sum_col
    s = f"SUM(CAST({qident(sc)} AS float))" if sc else "CAST(0 AS float)"
    groups = [qident(g) for g in src.group_cols]
    if tc and sch != "bars":
        sel = ", ".join(groups + [f"CAST({qident(tc)} AS date)"])
        w = f" WHERE {qident(tc)} < {lit(until)}" if until else ""
        sql = (f"SELECT {sel}, COUNT_BIG(*), MIN({qident(tc)}), MAX({qident(tc)}), {s} FROM {qname(sch, tab)}{w} "
               f"GROUP BY {sel}")
        out = {}
        for r in fab.query(sql):
            out[tuple(r[:len(groups) + 1])] = DayStat(int(r[-4]), r[-3], r[-2], r[-1])
        return out
    mm = f"MIN({qident(tc)}), MAX({qident(tc)})" if tc else "NULL, NULL"
    r = fab.query(f"SELECT COUNT_BIG(*), {mm}, {s} FROM {qname(sch, tab)}")[0]
    return {(None,): DayStat(int(r[0]), r[1], r[2], r[3])}


def compare(src_stats: dict, tgt_stats: dict, label: str, rel=1e-9) -> Result:
    res = Result(label)
    res.src_rows = sum(v.n for v in src_stats.values())
    res.tgt_rows = sum(v.n for v in tgt_stats.values())
    res.days = len(src_stats)
    for k in sorted(set(src_stats) | set(tgt_stats), key=lambda x: tuple(str(i) for i in x)):
        a, b = src_stats.get(k), tgt_stats.get(k)
        name = "/".join(str(i) for i in k)
        if a is None:
            res.problems.append(f"{name}: only in target ({b.n} rows)")
        elif b is None:
            res.problems.append(f"{name}: missing in target ({a.n} rows in source)")
        else:
            if a.n != b.n:
                res.problems.append(f"{name}: count source={a.n} target={b.n}")
            if a.tmin != b.tmin or a.tmax != b.tmax:
                res.problems.append(f"{name}: min/max source={a.tmin}/{a.tmax} target={b.tmin}/{b.tmax}")
            if not close(a.total, b.total, rel):
                res.problems.append(f"{name}: sum source={a.total} target={b.total}")
    return res


def until_for(fab: Fabric, src, override):
    """Quest tables: what was loaded (max slice_to of ok log rows), unless overridden. Others: None."""
    if override is not None:
        return override
    if src.target.startswith(("market.", "trading.")):
        v = fab.scalar("SELECT MAX(slice_to) FROM meta.load_log WHERE target_table = ? AND status = 'ok'",
                       (src.target,))
        return v
    return None


def verify_table(fab: Fabric, src, until_override=None) -> Result:
    until = until_for(fab, src, until_override)
    if src.target.startswith(("market.", "trading.")) and until is None:
        r = Result(src.target)
        r.problems.append("nothing loaded (no ok slice in meta.load_log)")
        return r
    src.describe()
    return compare(src.expected(until), target_stats(fab, src, until), src.target)


def format_results(results: list[Result]) -> str:
    w = max([len(r.target) for r in results] + [5])
    lines = [f"{'table':<{w}}  {'source_rows':>13}  {'target_rows':>13}  {'days':>5}  status"]
    for r in results:
        lines.append(f"{r.target:<{w}}  {r.src_rows:>13,}  {r.tgt_rows:>13,}  {r.days:>5}  "
                     f"{'OK' if r.ok else 'MISMATCH (%d)' % len(r.problems)}")
    for r in results:
        for p in r.problems[:10]:
            lines.append(f"  ! {r.target}: {p}")
        if len(r.problems) > 10:
            lines.append(f"  ! {r.target}: ... {len(r.problems) - 10} more")
    tot_s, tot_t = sum(r.src_rows for r in results), sum(r.tgt_rows for r in results)
    lines.append(f"{'TOTAL':<{w}}  {tot_s:>13,}  {tot_t:>13,}")
    return "\n".join(lines)


def mirror_status(fab: Fabric, targets: list[str]) -> dict:
    """{'schema.table': (is_replicated, is_tracked_by_trident_link, has_pk, has_columnstore)} from sys.tables."""
    rows = fab.query(
        "SELECT s.name + '.' + t.name, CAST(t.is_replicated AS int), CAST(t.is_tracked_by_trident_link AS int), "
        "(SELECT COUNT(*) FROM sys.indexes i WHERE i.object_id = t.object_id AND i.is_primary_key = 1), "
        "(SELECT COUNT(*) FROM sys.indexes i WHERE i.object_id = t.object_id AND i.type IN (5, 6)) "
        "FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id")
    want = set(targets)
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in rows if r[0] in want}


def format_mirror(status: dict) -> str:
    lines = [f"{'table':<44} {'is_replicated':>13} {'trident_link':>12} {'pk':>3} {'columnstore':>11}"]
    for k in sorted(status):
        r, tl, pk, cs = status[k]
        lines.append(f"{k:<44} {r:>13} {tl:>12} {pk:>3} {cs:>11}")
    return "\n".join(lines)
