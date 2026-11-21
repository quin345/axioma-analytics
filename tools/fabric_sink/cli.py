"""CLI: python -m tools.fabric_sink {init,load,verify,status,rebuild} [--tables a,b] [--until ISO]"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import time

from .catalog import build_sources
from .config import load_config
from .db import Fabric
from .loader import Loader, init_db
from .model import floor_hour, parse_ts
from .verify import format_mirror, format_results, mirror_status, verify_table


def log(msg):
    print(f"{dt.datetime.now(dt.timezone.utc):%H:%M:%S} {msg}", flush=True)


def pick(sources: dict, spec: str | None) -> dict:
    if not spec:
        return sources
    want = [x.strip() for x in spec.split(",") if x.strip()]
    out = {}
    for w in want:
        hit = {k: v for k, v in sources.items() if k == w or k.split(".")[0] == w or k.split(".")[1] == w
               or (w.endswith("*") and k.startswith(w[:-1]))}
        if not hit:
            raise SystemExit(f"unknown table/schema {w!r}; known: {', '.join(sources)}")
        out.update(hit)
    return out


def present(sources: dict) -> dict:
    """Leave out QuestDB sources whose table is gone (P9: ct_tick and ct_backfill_log are Fabric-only). Their
    Fabric tables stay as they are; `load` has nothing to copy and `verify` has no source to compare with."""
    out = {}
    for k, v in sources.items():
        if v.exists():
            out[k] = v
        else:
            log(f"skipped {k}: source table absent (Fabric-only since P9)")
    return out


def default_until() -> dt.datetime:
    return floor_hour(dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))


def storage_report(fab: Fabric) -> str:
    rows = fab.query(
        "SELECT s.name + '.' + t.name, SUM(CASE WHEN p.index_id IN (0,1,5) THEN p.row_count ELSE 0 END), "
        "SUM(p.reserved_page_count) * 8 / 1024.0 FROM sys.dm_db_partition_stats p "
        "JOIN sys.tables t ON t.object_id = p.object_id JOIN sys.schemas s ON s.schema_id = t.schema_id "
        "GROUP BY s.name, t.name ORDER BY 3 DESC")
    lines = [f"{'table':<40} {'rows':>14} {'reserved_MB':>12}"]
    for n, r, mb in rows:
        lines.append(f"{n:<40} {int(r):>14,} {float(mb):>12.1f}")
    lines.append(f"{'TOTAL':<40} {sum(int(r[1]) for r in rows):>14,} {sum(float(r[2]) for r in rows):>12.1f}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tools.fabric_sink", description=__doc__)
    ap.add_argument("cmd", choices=["init", "load", "verify", "status", "rebuild"])
    ap.add_argument("--tables", help="comma list: schema.table, table, schema, or prefix* (default all)")
    ap.add_argument("--until", help="QuestDB cutoff (UTC, exclusive); default: start of the current UTC hour")
    ap.add_argument("--workers", type=int, default=4, help="parallel bulk-load connections (default 4)")
    ap.add_argument("--limit-slices", type=int, help="load at most N pending slices per table (smoke test)")
    ap.add_argument("--force", action="store_true", help="reload slices even if the log says they are done")
    a = ap.parse_args(argv)

    cfg = load_config()
    log(f"target: {cfg.redacted()}")
    sources = present(pick(build_sources(), a.tables))
    until = parse_ts(a.until) if a.until else None
    fab = Fabric(cfg, log)
    t0 = time.time()
    try:
        if a.cmd == "init":
            init_db(fab, sources, log)
            log("schemas, meta tables and target tables ready")
        elif a.cmd == "load":
            u = until or default_until()
            log(f"loading up to {u:%Y-%m-%d %H:%M} UTC (QuestDB tables), workers={a.workers}")
            init_db(fab, sources, log)
            ld = Loader(cfg, a.workers, log)
            failed = 0
            for tgt, src in sources.items():
                st = ld.load_table(src, u, a.limit_slices, a.force)
                failed += st.slices_failed
                ld.finish_table(fab, src)
                log(f"== {tgt}: ok={st.slices_ok} failed={st.slices_failed} skipped={st.slices_skipped} "
                    f"rows={st.rows:,} in {time.time() - st.t0:.0f}s")
            log(f"load finished in {time.time() - t0:.0f}s, failed slices: {failed}")
            return 1 if failed else 0
        elif a.cmd == "verify":
            results = []
            for tgt, src in sources.items():
                t = time.time()
                r = verify_table(fab, src, until)
                log(f"verified {tgt}: {'OK' if r.ok else 'MISMATCH'} ({time.time() - t:.0f}s)")
                results.append(r)
            print(format_results(results))
            ms = mirror_status(fab, list(sources) + ["meta.load_log", "meta.datasets"])
            print("\nmirroring status (sys.tables):\n" + format_mirror(ms))
            not_mirrored = [k for k, v in ms.items() if v[0] != 1]
            if not_mirrored:
                print("NOT replicated: " + ", ".join(not_mirrored))
            return 0 if all(r.ok for r in results) and not not_mirrored else 1
        elif a.cmd == "rebuild":
            from .rebuild import rebuild_table
            bad = 0
            for tgt, src in sources.items():
                msg = rebuild_table(cfg, src, a.workers, log)
                log(f"== rebuild {tgt}: {msg}")
                bad += msg.startswith("FAILED")
            return 1 if bad else 0
        elif a.cmd == "status":
            print(storage_report(fab))
    finally:
        fab.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
