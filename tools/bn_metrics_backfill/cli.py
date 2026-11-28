"""python -m tools.bn_metrics_backfill --symbols BTCUSDT,ETHUSDT --from 2020-09-01 --to 2026-11-27 [--dry-run]

--dry-run downloads and verifies the files into the scratch directory and prints the plan; it never connects to Fabric.
"""
from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from . import core


def yesterday_utc() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="tools.bn_metrics_backfill", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", required=True, help="comma separated, e.g. BTCUSDT,ETHUSDT")
    ap.add_argument("--from", dest="d_from", type=dt.date.fromisoformat, default=dt.date(2020, 9, 1))
    ap.add_argument("--to", dest="d_to", type=dt.date.fromisoformat, default=None, help="default: yesterday UTC")
    ap.add_argument("--type", default="metrics", choices=sorted(core.BULK_TYPES))
    ap.add_argument("--scratch", type=Path, default=core.SCRATCH, help="download directory (outside the repo)")
    ap.add_argument("--dry-run", action="store_true", help="plan only; write nothing to Fabric")
    return ap.parse_args(argv)


def main(argv=None, *, out=print) -> int:
    a = parse_args(argv)
    bt = core.BULK_TYPES[a.type]
    d_to = a.d_to or yesterday_utc()
    symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if a.d_from > d_to:
        out("--from is after --to")
        return 2
    plans, rc = [], 0
    for s in symbols:
        p = core.plan_symbol(bt, s, a.d_from, d_to, scratch=a.scratch, log=out)
        plans.append(p)
        if p.missing_listing:
            out(f"{s}: no {bt.name} files in the bulk store, skipped")
            continue
        out(f"{s}: available from {p.available_from}; in range {p.first}..{p.last}; files {p.files}; rows {p.rows}; "
            f"checksum ok {p.ok}/{p.files}" + (f"; FAILED {len(p.bad)}" if p.bad else ""))
        if p.bad:
            rc = 1
    if a.dry_run:
        out("dry run: nothing written")
        return rc
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    fab = Fabric(load_config(), log=out)
    try:
        fab.execute(core.ddl(bt))
        for p in plans:
            if p.missing_listing or not p.days:
                continue
            r = core.load_symbol(bt, p.symbol, p.days, fab, scratch=a.scratch, log=out)
            out(f"{p.symbol}: sent {r['sent']} inserted {r['inserted']} duplicate {r['duplicate']}"
                + (f" REFUSED {len(r['bad'])} days" if r["bad"] else ""))
            if r["bad"]:
                rc = 1
    finally:
        fab.close()
    return rc
