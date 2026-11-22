"""CLI: python -m tools.trade_warehouse {sync,scorecard,scorecard-compare,report,instances}

  sync        mirror every instance journal into QuestDB and Fabric trading.* (incremental, idempotent; a Fabric
              failure is logged and retried by the next run, it never fails the QuestDB sync; --no-fabric / TW_FABRIC=0)
  scorecard   one-screen table per instance with the CONTINUE / DROP / NEED MORE DATA verdict
              (--source fabric|questdb|journals, default fabric since P9: QuestDB at_* keep 47 h; --week 2026-W46)
  scorecard-compare   the P7a gate: the scorecard of one ISO week from QuestDB and from Fabric must be identical
  report      the full execution analysis (markdown + PNG + CSV) into research/output/execution/
  instances   list the discovered instance journals
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

from dataplane import p9

from . import journal_src as js


def _instances(args):
    return js.discover(Path(args.state_root) if args.state_root else None)


def cmd_instances(args) -> int:
    for i in _instances(args):
        print(f"{i.name:<8} {i.timeframe:<5} {i.db_path}")
    return 0


def cmd_sync(args) -> int:
    from .questdb import QuestDB
    from .sync import Syncer
    db = QuestDB(args.questdb)
    if not db.ping():
        print(f"QuestDB not reachable at {args.questdb}", file=sys.stderr)
        return 2
    t0 = time.time()
    instances = _instances(args)
    horizon = int(args.qdb_horizon_h * 3_600_000) if args.qdb_horizon_h > 0 else None
    res = Syncer(db, prefix=args.prefix, window_ms=int(args.window_h * 3_600_000), batch=args.batch,
                 horizon_ms=horizon).sync(instances)
    for inst, tables in res.items():
        parts = [f"{t}={r.written}" + (f"(+cols {','.join(r.added_columns)})" if r.added_columns else "")
                 for t, r in tables.items()]
        print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} sync {inst}: " + " ".join(parts))
    print(f"done in {time.time() - t0:.1f}s")
    if args.fabric:
        _sync_fabric(args, instances)
    return 0


def _sync_fabric(args, instances, store=None) -> bool:
    """Second leg of `sync`: the same journals into Fabric trading.*. Never raises (the QuestDB leg already
    succeeded); a failure is printed and the next run catches up from Fabric's own high-water marks."""
    from .fabric_sync import FabricSyncer
    t0 = time.time()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    fab = None
    try:
        if store is None:
            store, fab = _fabric_store(quiet=False)
        res = FabricSyncer(store, prefix=args.prefix, window_ms=int(args.window_h * 3_600_000),
                           batch=args.batch).sync(instances)
    except Exception as e:                                   # noqa: BLE001 - Fabric must not break the sync job
        print(f"{stamp} fabric sync FAILED ({type(e).__name__}: {str(e)[:300]}); will retry next run")
        return False
    finally:
        if fab is not None:
            try:
                fab.close()
            except Exception:                                # noqa: BLE001
                pass
    bad = []
    for inst, tables in res.items():
        parts = [f"{t}={r.written}" + (f"(+cols {','.join(r.added_columns)})" if r.added_columns else "")
                 + (" ERROR" if r.error else "") for t, r in tables.items()]
        bad += [f"{inst}/{t}: {r.error}" for t, r in tables.items() if r.error]
        print(f"{stamp} fabric {inst}: " + " ".join(parts))
    for b in bad:
        print(f"{stamp} fabric sync error {b}; will retry next run")
    print(f"fabric done in {time.time() - t0:.1f}s")
    return not bad


def _fabric_store(quiet: bool = True):
    """(FabricStore, Fabric connection). quiet: log to stderr (stdout carries the scorecard)."""
    from tools.fabric_sink.config import load_config
    from .fabric import FabricStore, quick_fabric

    def lg(m):
        print(f"fabric: {m}", file=sys.stderr if quiet else sys.stdout)
    fab = quick_fabric(load_config(), lg)
    return FabricStore(fab, log=lg), fab


def _load(args):
    from . import load
    if args.source == "questdb":
        from .questdb import QuestDB
        return load.from_questdb(QuestDB(args.questdb), prefix=args.prefix)
    if args.source == "fabric":
        store, fab = _fabric_store()
        try:
            return load.from_fabric(store, prefix=args.prefix)
        finally:
            fab.close()
    return load.from_journals(_instances(args))


def cmd_scorecard(args) -> int:
    from . import scorecard
    data = _load(args)
    quotes = None
    if args.quotes == "kusto":
        from .quotes import KustoQuotes
        quotes = KustoQuotes(cache_dir=Path(args.cache))
    text, rows = scorecard.weekly(data, quotes=quotes, days=args.days, now_ms=None, week=args.week)
    print(text)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1, default=str))
    return 0


def last_complete_week(now=None) -> str:
    import datetime as dt
    now = now or dt.datetime.now(dt.timezone.utc)
    y, w, _ = (now - dt.timedelta(days=7)).isocalendar()
    return f"{y}-W{w:02d}"


def compare_scorecards(a: dict, b: dict, week: str, quotes=None, names=("questdb", "fabric")) -> tuple[bool, str]:
    """(identical?, message). Compares the scorecard text and rows of one ISO week, and reports the number of
    rows per journal table and instance that the two sources hold (differences outside the week are only noted)."""
    import difflib
    from . import scorecard
    ta, ra = scorecard.weekly(a, quotes=quotes, week=week)
    tb, rb = scorecard.weekly(b, quotes=quotes, week=week)
    same_rows = json.dumps(ra, sort_keys=True, default=str) == json.dumps(rb, sort_keys=True, default=str)
    notes = []
    for t in sorted(set(a) | set(b)):
        ca = {} if a.get(t) is None or a[t].empty else a[t].groupby("instance").size().to_dict()
        cb = {} if b.get(t) is None or b[t].empty else b[t].groupby("instance").size().to_dict()
        if ca != cb:
            notes.append(f"  rows differ in {t}: {names[0]}={ca} {names[1]}={cb}")
    tail = ("\nnote: raw row counts differ (all weeks):\n" + "\n".join(notes)) if notes else ""
    if ta == tb and same_rows:
        return True, f"IDENTICAL week {week}: {len(ta.splitlines())} scorecard lines, {len(ra)} instance rows{tail}"
    diff = "\n".join(difflib.unified_diff(ta.splitlines(), tb.splitlines(), names[0], names[1], lineterm=""))
    return False, f"DIFFERENT week {week}\n{diff}{tail}"


def cmd_scorecard_compare(args) -> int:
    from . import load
    from .questdb import QuestDB
    quotes = None
    if args.quotes == "kusto":
        from .quotes import KustoQuotes
        quotes = KustoQuotes(cache_dir=Path(args.cache))
    week = args.week or last_complete_week()
    a = load.from_questdb(QuestDB(args.questdb), prefix=args.prefix)
    store, fab = _fabric_store()
    try:
        b = load.from_fabric(store, prefix=args.prefix)
    finally:
        fab.close()
    ok, msg = compare_scorecards(a, b, week, quotes)
    print(msg)
    return 0 if ok else 1


def cmd_report(args) -> int:
    from . import report
    data = _load(args)
    quotes = None
    if args.quotes == "kusto":
        from .quotes import KustoQuotes
        quotes = KustoQuotes(cache_dir=Path(args.cache))
    out = report.build(data, Path(args.out), quotes=quotes)
    print(f"wrote {out}")
    return 0


def main(argv=None) -> int:
    root = Path(__file__).resolve().parents[2]
    p = argparse.ArgumentParser(prog="python -m tools.trade_warehouse")
    p.add_argument("--state-root", default=None, help="where to look for */autotrade.db (default ctrader_autotrade/state)")
    p.add_argument("--questdb", default="http://127.0.0.1:9000")
    p.add_argument("--prefix", default="", help="table name prefix (tests)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("instances")
    s = sub.add_parser("sync")
    s.add_argument("--window-h", type=float, default=6.0, help="re-read window for mutable tables (signals, orders, bars)")
    s.add_argument("--batch", type=int, default=2000)
    s.add_argument("--qdb-horizon-h", type=float, default=float(os.environ.get("TW_QDB_HORIZON_H", p9.QDB_RETENTION_HOURS)),
                   help="QuestDB leg: send only journal rows of the last N hours (P9: at_* keep 47 h; default p9.QDB_RETENTION_HOURS = 48); 0 = all")
    s.add_argument("--fabric", action=argparse.BooleanOptionalAction, default=os.environ.get("TW_FABRIC", "1") != "0",
                   help="also write Fabric trading.* (default on; TW_FABRIC=0 turns it off)")
    for name in ("scorecard", "scorecard-compare", "report"):
        c = sub.add_parser(name)
        if name != "scorecard-compare":
            c.add_argument("--source", choices=("journals", "questdb", "fabric"),
                           default=(os.environ.get("TW_SCORECARD_SOURCE", "fabric") if name == "scorecard"
                                    else "journals"),
                           help="scorecard default fabric (P9: QuestDB at_* keep only 47 h); env TW_SCORECARD_SOURCE")
        c.add_argument("--quotes", choices=("kusto", "none"), default="none" if name == "scorecard-compare" else "kusto",
                       help="reference quotes for the slot-end / delay legs (agg_dom); none = journal only")
        c.add_argument("--cache", default=str(root / "research" / "output" / "execution" / "quote_cache"))
        if name == "scorecard-compare":
            c.add_argument("--week", default=None, help="ISO week, e.g. 2026-W46 (default: the last complete week)")
        elif name == "scorecard":
            c.add_argument("--days", type=int, default=None, help="only trades of the last N days (default: all)")
            c.add_argument("--week", default=None, help="only trades that exited in this ISO week, e.g. 2026-W46")
            c.add_argument("--json", default=None)
        else:
            c.add_argument("--out", default=str(root / "research" / "output" / "execution"))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    return {"instances": cmd_instances, "sync": cmd_sync, "scorecard": cmd_scorecard,
            "scorecard-compare": cmd_scorecard_compare, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
