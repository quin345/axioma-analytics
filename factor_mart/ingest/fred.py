"""FRED public CSV: https://fred.stlouisfed.org/graph/fredgraph.csv?id=<series>.

The header is `observation_date,<ID>` (older files: `DATE,<ID>`). A missing value is '.', those rows are skipped.
Same approach as tools/macro_daily/fred.py on the research-data branch: default urllib User-Agent, retries."""
import csv
import datetime as dt
import io
import time
import urllib.request

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"


def fetch(series: str, timeout: float = 60, attempts: int = 4, sleep: float = 5.0) -> bytes:
    url = URL.format(series=series)
    for i in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.read()
        except (OSError, TimeoutError):
            if i == attempts - 1:
                raise
            time.sleep(sleep * (i + 1))
    raise RuntimeError("unreachable")


def parse(payload: bytes, series: str) -> dict[dt.date, float]:
    """-> {obs_date: value}. Fails loudly on an unexpected header so a format change never loads silently."""
    rd = csv.reader(io.StringIO(payload.decode("utf-8")))
    header = [h.strip() for h in next(rd)]
    if len(header) != 2 or header[0].lower() not in ("observation_date", "date") or header[1] != series:
        raise ValueError(f"unexpected FRED header for {series}: {header!r}")
    out: dict[dt.date, float] = {}
    for row in rd:
        if len(row) != 2:
            continue
        d, v = row[0].strip(), row[1].strip()
        if not d or v in ("", "."):
            continue
        out[dt.date.fromisoformat(d)] = float(v)
    return out
