"""python -m tools.ctrader_bars --env-file F [--symbol XAUUSD.pro] [--store-symbol XAUUSD] [--periods all] [--cycle-s 60]

Read-only with the broker. Collects every available trendbar (OHLCV) of the symbol, every period, into Fabric SQL
`bars.ctrader_ohlcv` (closed bars only), then keeps it current. Exit 1 on any broker error (the unit restarts it); SIGTERM stops the reactor and exits 0."""
import argparse
import logging
import signal
import sys

from tools.ctrader_backfill import _vendor  # noqa: F401  (vendored ctrader_open_api)
from .paging import PERIOD_MS


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--symbol", default=None, help="broker-side symbol name (default: first of env `symbols`)")
    ap.add_argument("--store-symbol", default="XAUUSD", help="value of the symbol column in Fabric")
    ap.add_argument("--periods", default="all", help="comma list of M1,M5,H1,... or 'all'")
    ap.add_argument("--cycle-s", type=int, default=60)
    ap.add_argument("--once", action="store_true", help="one backfill + live cycle, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("ctrader_bars")

    from twisted.internet import reactor
    from tools.ctrader_backfill.config import load_creds
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    from .collector import BarSession, run
    from .fabric_store import FabricBarStore

    periods = list(PERIOD_MS) if a.periods == "all" else [p.strip().upper() for p in a.periods.split(",") if p.strip()]
    unknown = [p for p in periods if p not in PERIOD_MS]
    if unknown:
        log.error("unknown periods %s", unknown)
        return 2
    creds = load_creds(a.env_file)
    symbol = a.symbol or creds.symbols[0]
    log.info("broker=%s account=%s host=%s symbol=%s store=%s token_source=%s fingerprint=%s",
             creds.broker, creds.account_id, creds.host, symbol, a.store_symbol, creds.token_source, creds.token_fp)
    fab = Fabric(load_config(), log=log.warning)
    store = FabricBarStore(fab, creds.broker, creds.account_id, a.store_symbol)
    store.ensure_schema()
    session = BarSession(creds)
    rc = {"v": 0}

    def fail(f):
        log.error("ABORT: %s", f.getErrorMessage())
        rc["v"] = 1

    d = run(session, store, symbol, periods, cycle_s=a.cycle_s, once=a.once)
    d.addErrback(fail)
    d.addBoth(lambda _: (session.close(), fab.close(), reactor.stop()))
    signal.signal(signal.SIGTERM, lambda *_: reactor.callFromThread(reactor.stop))
    reactor.run()
    return rc["v"]


if __name__ == "__main__":
    sys.exit(main())
