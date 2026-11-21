"""Load-path benchmark on one day of ct_tick: python -I -m tools.fabric_sink.bench [--day 2026-11-10].

Methods: executemany (parameter arrays), bulkcopy (tuples), bulkcopy_arrow, multi-row INSERT; target
heap / PK rowstore (IGNORE_DUP_KEY, PAGE compression). Slow methods run on a subset and report rows/s. Uses schema `bench`
(created and dropped here; nothing else is touched)."""
from __future__ import annotations

import argparse
import time

import pyarrow as pa

from .config import load_config
from .db import Fabric
from .questdb import QuestDB
from .schema import Col, arrow_schema, create_table_sql, qname

TIME = "ts"


def naive(tb: pa.Table) -> pa.Table:
    i = tb.schema.get_field_index("ts")
    return tb.set_column(i, "ts", tb.column(i).cast(pa.timestamp("us")))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="2026-11-10")
    ap.add_argument("--subset", type=int, default=50_000)
    a = ap.parse_args(argv)
    q = QuestDB()
    cols = [Col(n, t, 16) for n, t in q.columns("ct_tick")]
    sch = arrow_schema(cols)
    nxt = (time.mktime(time.strptime(a.day, "%Y-%m-%d")) + 86400)
    nxt = time.strftime("%Y-%m-%d", time.gmtime(nxt))
    t0 = time.time()
    tb = naive(pa.Table.from_batches(list(q.export_batches(
        f"select * from ct_tick where ts >= '{a.day}' and ts < '{nxt}'", sch))))
    print(f"export {tb.num_rows} rows in {time.time() - t0:.1f}s")
    f = Fabric(load_config())
    f.execute("IF SCHEMA_ID(N'bench') IS NULL EXEC(N'CREATE SCHEMA bench AUTHORIZATION dbo')")
    names = [c.name for c in cols]
    res = []

    def fresh(name, pk):
        f.execute(f"IF OBJECT_ID(N'bench.{name}', N'U') IS NOT NULL DROP TABLE bench.{name}")
        f.execute(create_table_sql("bench", name, cols, pk, f"pk_{name}"))

    def timed(label, name, fn, n):
        t = time.time()
        fn()
        dt = time.time() - t
        cnt = f.scalar(f"select count(*) from {qname('bench', name)}")
        res.append((label, n, cnt, dt, n / dt))
        print(f"{label:46s} rows={n:>9} in_table={cnt:>9} {dt:7.1f}s {n / dt:>10.0f} rows/s", flush=True)

    sub = tb.slice(0, a.subset)

    def bulk_arrow(name, table, bs=0):
        def go():
            cur = f.cursor()
            cur.bulkcopy_arrow(qname("bench", name), table, batch_size=bs, timeout=0, column_mappings=names)
        return go

    PK = ("ts", "broker", "symbol_id", "side", "price")
    for cs, tag in ((None, "heap"), (PK, "PK rowstore")):
        fresh("t_arrow", cs)
        timed(f"bulkcopy_arrow full day, {tag}", "t_arrow", bulk_arrow("t_arrow", tb), tb.num_rows)
    fresh("t_arrow2", PK)
    timed("bulkcopy_arrow full day, PK, batch_size=102400", "t_arrow2", bulk_arrow("t_arrow2", tb, 102400),
          tb.num_rows)
    fresh("t_bc", PK)
    rows = list(zip(*[sub.column(n).to_pylist() for n in names]))

    def bc():
        f.cursor().bulkcopy(qname("bench", "t_bc"), rows, timeout=0, column_mappings=names)
    timed("bulkcopy tuples (subset), PK", "t_bc", bc, len(rows))
    fresh("t_em", None)
    ph = ",".join("?" * len(names))
    sql = f"INSERT INTO {qname('bench', 't_em')} ({','.join(names)}) VALUES ({ph})"
    small = rows[:20_000]

    def em():
        cur = f.cursor()
        f.conn.autocommit = False
        cur.executemany(sql, small)
        f.conn.commit()
        f.conn.autocommit = True
    timed("executemany (20k subset), heap", "t_em", em, len(small))
    fresh("t_mr", None)
    per = 2000 // len(names)
    small2 = rows[:5_000]

    def mr():
        cur = f.cursor()
        for i in range(0, len(small2), per):
            ch = small2[i:i + per]
            s = f"INSERT INTO {qname('bench', 't_mr')} ({','.join(names)}) VALUES " + ",".join(
                [f"({ph})"] * len(ch))
            cur.execute(s, [v for r in ch for v in r])
    timed("multi-row INSERT x%d (5k subset), heap" % per, "t_mr", mr, len(small2))
    for n in ("t_arrow", "t_arrow2", "t_bc", "t_em", "t_mr"):
        f.execute(f"DROP TABLE bench.{n}")
    f.execute("DROP SCHEMA bench")
    return res


if __name__ == "__main__":
    main()
