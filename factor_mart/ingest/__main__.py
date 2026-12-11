"""python -m factor_mart.ingest <command>

  fetch   [--series ID ...]   download every configured series (or the ones named), land and load them
  reload                      re-load every landed file in time order (rebuilds raw.observations from the landing zone)
  sample                      write synthetic landing files (two fetches, the second with a revision) and load them

Options: --db (env FACTOR_MART_DB, default factor_mart/data/factor_mart.duckdb),
         --landing (env FACTOR_MART_LANDING, default factor_mart/data/landing)."""
from __future__ import annotations

import argparse
import datetime as dt
import os
import pathlib
import sys

from . import fred, sample, sources, store, yahoo

HERE = pathlib.Path(__file__).resolve().parent.parent
PARSERS = {"fred": (fred.fetch, fred.parse), "yahoo": (yahoo.fetch, yahoo.parse)}


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)


def ingest(con, landing, source, series, payload, fetched_at) -> int:
    path = store.land(landing, source, series, payload, fetched_at)
    rows = PARSERS[source][1](payload, series)
    n = store.load(con, source, series, rows, fetched_at, str(path.relative_to(landing)))
    print(f"{source:5} {series:24} {len(rows):6} rows in file, {n:6} new vintages")
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factor_mart.ingest")
    ap.add_argument("command", choices=["fetch", "reload", "sample"])
    ap.add_argument("--series", nargs="*")
    ap.add_argument("--db", default=os.environ.get("FACTOR_MART_DB", str(HERE / "data" / "factor_mart.duckdb")))
    ap.add_argument("--landing", default=os.environ.get("FACTOR_MART_LANDING", str(HERE / "data" / "landing")))
    a = ap.parse_args(argv)
    landing = pathlib.Path(a.landing)
    pathlib.Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    con = store.connect(a.db)
    failed = 0
    if a.command == "fetch":
        for source, catalog in sources.SOURCES.items():
            for s in catalog:
                if a.series and s not in a.series:
                    continue
                try:
                    ingest(con, landing, source, s, PARSERS[source][0](s), now())
                except Exception as e:  # one bad series never stops the others; exit code says so
                    failed += 1
                    print(f"{source:5} {s:24} FAILED: {e}", file=sys.stderr)
    elif a.command == "reload":
        for path in sorted(landing.glob("*/*/*.*"), key=lambda p: p.stem):
            source, series = path.parts[-3], next(
                s for s in sources.SOURCES[path.parts[-3]] if s.replace("=", "_") == path.parts[-2])
            ingest(con, landing, source, series, path.read_bytes(), store.unstamp(path.stem))
    else:
        t0 = dt.datetime(2026, 12, 9, 1, 0, 0)
        for i, revise in enumerate((False, True)):
            for source, s, payload in sample.payloads(revise=revise):
                ingest(con, landing, source, s, payload, t0 + dt.timedelta(days=i))
    con.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
