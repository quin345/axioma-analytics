"""CLI: python -m tools.trade_warehouse {sync,scorecard,report,instances}

  sync        mirror every instance journal into QuestDB (incremental, idempotent)
  scorecard   one-screen table per instance with the CONTINUE / DROP / NEED MORE DATA verdict
  report      the full execution analysis (markdown + PNG + CSV) into research/output/execution/
  instances   list the discovered instance journals
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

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
    res = Syncer(db, prefix=args.prefix, window_ms=int(args.window_h * 3_600_000), batch=args.batch).sync(_instances(args))
    for inst, tables in res.items():
        parts = [f"{t}={r.written}" + (f"(+cols {','.join(r.added_columns)})" if r.added_columns else "")
                 for t, r in tables.items()]
        print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} sync {inst}: " + " ".join(parts))
    print(f"done in {time.time() - t0:.1f}s")
    return 0


def _load(args):
    from . import load
    if args.source == "questdb":
        from .questdb import QuestDB
        return load.from_questdb(QuestDB(args.questdb), prefix=args.prefix)
    return load.from_journals(_instances(args))


def cmd_scorecard(args) -> int:
    from . import scorecard
    data = _load(args)
    quotes = None
    if args.quotes == "kusto":
        from .quotes import KustoQuotes
        quotes = KustoQuotes(cache_dir=Path(args.cache))
    text, rows = scorecard.weekly(data, quotes=quotes, days=args.days, now_ms=None)
    print(text)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1, default=str))
    return 0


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
    for name in ("scorecard", "report"):
        c = sub.add_parser(name)
        c.add_argument("--source", choices=("journals", "questdb"), default="questdb" if name == "scorecard" else "journals")
        c.add_argument("--quotes", choices=("kusto", "none"), default="kusto",
                       help="reference quotes for the slot-end / delay legs (agg_dom); none = journal only")
        c.add_argument("--cache", default=str(root / "research" / "output" / "execution" / "quote_cache"))
        if name == "scorecard":
            c.add_argument("--days", type=int, default=None, help="only trades of the last N days (default: all)")
            c.add_argument("--json", default=None)
        else:
            c.add_argument("--out", default=str(root / "research" / "output" / "execution"))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    return {"instances": cmd_instances, "sync": cmd_sync, "scorecard": cmd_scorecard, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
