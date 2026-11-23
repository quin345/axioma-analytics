"""python -m tools.ctrader_backfill --env-file F [--from D --to D] [--sides bid,ask] [--expect-zero-new]

Writes to Fabric market.ct_tick (primary) and, while it still exists, QuestDB ct_tick. Env: BACKFILL_FABRIC=0 /
BACKFILL_QDB=0 switch a target off (BACKFILL_QDB unset = auto: QuestDB only while its ct_tick table exists, P9).
The run reports rows inserted vs duplicate (Fabric); --expect-zero-new exits 3
when anything new was inserted (the P7b gate: a re-run of an already loaded window adds nothing)."""
import argparse
import datetime as dt
import logging
import os
import sys

from .checkpoint import Checkpoint
from .config import load_creds
from .runner import days_between, run
from .sinks import build_sinks

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--symbol", default=None, help="broker-side symbol name (default: first of env `symbols`, e.g. XAUUSD.pro)")
    ap.add_argument("--store-symbol", default="XAUUSD", help="value of the ct_tick.symbol column")
    ap.add_argument("--from", dest="first", default="2025-12-11")
    ap.add_argument("--to", dest="last", default=dt.datetime.now(dt.timezone.utc).date().isoformat())
    ap.add_argument("--sides", default="bid,ask")
    ap.add_argument("--questdb", default="http://127.0.0.1:9000")
    ap.add_argument("--checkpoint", default=os.path.join(HERE, "checkpoint.jsonl"))
    ap.add_argument("--expect-zero-new", action="store_true",
                    help="exit 3 if any row was newly inserted (re-run check; needs the Fabric target)")
    ap.add_argument("--newest-first", action="store_true", help="walk days from --to down to --from")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("backfill")

    from twisted.internet import reactor
    from .session import ReadOnlySession

    creds = load_creds(a.env_file)
    log.info("access token source=%s fingerprint=%s", creds.token_source, creds.token_fp)
    days = list(days_between(dt.date.fromisoformat(a.first), dt.date.fromisoformat(a.last)))
    if a.newest_first:
        days.reverse()
    sink = build_sinks(a.questdb)
    sink.ensure()
    log.info("targets: %s", ", ".join(x.name for x in sink.sinks))
    ckpt = Checkpoint(a.checkpoint)
    session = ReadOnlySession(creds)
    log.info("broker=%s account=%s host=%s days=%d", creds.broker, creds.account_id, creds.host, len(days))
    rc = {"v": 0}

    def done(total):
        log.info("finished: %s", total)
        if a.expect_zero_new and (total.inserted or total.unknown):
            log.error("expected zero new rows but %d were inserted (%d rows of unknown status: no Fabric target)",
                      total.inserted, total.unknown)
            rc["v"] = 3

    def fail(f):
        log.error("ABORT: %s", f.getErrorMessage())
        rc["v"] = 1

    from twisted.internet import threads
    d = run(session, sink, ckpt, creds, a.symbol or creds.symbols[0], days,
            a.store_symbol, tuple(a.sides.split(",")), call=threads.deferToThread)
    d.addCallbacks(done, fail)
    d.addBoth(lambda _: (session.close(), reactor.stop()))
    reactor.run()
    return rc["v"]


if __name__ == "__main__":
    sys.exit(main())
