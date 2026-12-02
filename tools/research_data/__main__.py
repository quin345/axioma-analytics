"""python -m tools.research_data [--fred all|DFII10,...] [--cftc-from 2010] [--skip-cftc]

Loads research inputs into Fabric SQL: FRED daily series into market.fred_daily, CFTC disaggregated positioning into
market.cftc_disagg_weekly. Idempotent. Nothing is written to the local disk except logs.
"""
import argparse
import datetime as dt
import logging
import sys

from .cftc import TFF_URL, fetch_zip, parse_tff_zip, parse_zip
from .store import ResearchStore

FRED_SERIES = {
    "DFII10": "10-year TIPS real yield",
    "T10YIE": "10-year breakeven inflation",
    "DGS2": "2-year Treasury yield",
    "DFF": "effective federal funds rate",
    "DTWEXBGS": "broad trade-weighted US dollar index",
    "GVZCLS": "CBOE gold volatility index",
}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fred", default="all")
    ap.add_argument("--cftc-from", type=int, default=2010)
    ap.add_argument("--skip-cftc", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("research_data")

    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    from tools.macro_daily.fred import fetch_csv, parse_csv

    fab = Fabric(load_config(), log=log.warning)
    store = ResearchStore(fab)
    try:
        store.ensure()
        series = list(FRED_SERIES) if a.fred == "all" else [s.strip() for s in a.fred.split(",") if s.strip()]
        for sid in series:
            if sid not in FRED_SERIES:
                log.error("unknown FRED series %s", sid)
                return 2
            data = parse_csv(fetch_csv(sid), sid)
            ins, upd = store.sync_fred(sid, data)
            log.info("FRED %s (%s): %d obs, last %s, inserted %d, updated %d",
                     sid, FRED_SERIES[sid], len(data), max(data), ins, upd)
        if not a.skip_cftc:
            total = 0
            for year in range(a.cftc_from, dt.date.today().year + 1):
                data = fetch_zip(year)
                if data is None:
                    log.warning("CFTC %d: no file", year)
                    continue
                rows = parse_zip(data)
                total += store.insert_cftc(rows)
                log.info("CFTC %d: %d rows for %d contracts", year, len(rows), len({r["contract_code"] for r in rows}))
            log.info("CFTC disaggregated total rows submitted: %d", total)
            total = 0
            for year in range(a.cftc_from, dt.date.today().year + 1):
                data = fetch_zip(year, url=TFF_URL)
                if data is None:
                    log.warning("CFTC TFF %d: no file", year)
                    continue
                rows = parse_tff_zip(data)
                total += store.insert_tff(rows)
                log.info("CFTC TFF %d: %d rows for %d contracts", year, len(rows), len({r["contract_code"] for r in rows}))
            log.info("CFTC TFF total rows submitted: %d", total)
    finally:
        fab.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
