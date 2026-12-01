"""FRED public CSV endpoint (no API key). A missing observation is written as '.'; those rows are skipped."""
import csv
import datetime as dt
import io
import urllib.request

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"

SERIES = {
    # series id -> (Fabric table, value column, description)
    "DGS10": ("market.us_treasury_10y", "yield_pct", "US 10-year Treasury constant maturity, percent, daily"),
    "VIXCLS": ("market.vix_index", "close", "CBOE VIX index, daily close"),
}


def fetch_csv(series, timeout=60, attempts=4, sleep=5.0):
    """GET the series CSV; retries on network errors and timeouts (a read can stall on a transient connection)."""
    import time
    # No custom User-Agent: from this environment FRED stalls on any non-default UA (measured 2026-12-01); the
    # default urllib UA answers in well under a second.
    url = URL.format(series=series)
    for i in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.read().decode("utf-8")
        except (OSError, TimeoutError):
            if i == attempts - 1:
                raise
            time.sleep(sleep * (i + 1))


def parse_csv(text, series):
    """-> {date: float} for the series; rows with a missing value ('.' or empty) are skipped.
    Fails loudly if the header does not look like FRED's (date column + series id column)."""
    rd = csv.reader(io.StringIO(text))
    header = next(rd)
    if len(header) != 2 or header[1].strip() != series:
        raise ValueError(f"unexpected FRED header for {series}: {header!r}")
    out = {}
    for row in rd:
        if len(row) != 2:
            raise ValueError(f"bad row for {series}: {row!r}")
        d, v = row[0].strip(), row[1].strip()
        if not v or v == ".":
            continue
        out[dt.date.fromisoformat(d)] = float(v)
    if not out:
        raise ValueError(f"no observations parsed for {series}")
    return out
