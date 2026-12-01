"""python -m tools.macro_daily [--series DGS10,VIXCLS]

Fetches the FRED series and syncs them into Fabric SQL (market.us_treasury_10y, market.vix_index). Idempotent: a re-run
inserts only new dates and updates only revised values. Exit 1 on any error (the timer runs it again next day)."""
import argparse
import logging
import sys

from .fred import SERIES, fetch_csv, parse_csv
from .store import MacroStore


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--series", default=",".join(SERIES))
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("macro_daily")

    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric

    wanted = [s.strip() for s in a.series.split(",") if s.strip()]
    unknown = [s for s in wanted if s not in SERIES]
    if unknown:
        log.error("unknown series %s (known: %s)", unknown, list(SERIES))
        return 2
    fab = Fabric(load_config(), log=log.warning)
    store = MacroStore(fab)
    try:
        for sid in wanted:
            table, col, desc = SERIES[sid]
            series = parse_csv(fetch_csv(sid), sid)
            store.ensure(table, col)
            ins, upd = store.sync(table, col, f"FRED:{sid}", series)
            last = max(series)
            log.info("%s (%s): %d observations, last %s, inserted %d, updated %d", sid, desc, len(series), last, ins, upd)
    finally:
        fab.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
