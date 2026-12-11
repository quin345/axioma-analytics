"""Synthetic landing files in the exact FRED / Yahoo formats, for running the pipeline without network access.

The numbers are random walks, not market data: never quote a figure produced from them. A second fetch revises
two observations so the vintage logic has something to show."""
from __future__ import annotations

import datetime as dt
import json
import math
import random

from . import sources

START = dt.date(2012, 1, 3)
END = dt.date(2026, 12, 9)

LEVEL = {"DGS10": 2.0, "DGS2": 0.3, "SOFR": 1.8, "ECBESTRVOLWGTTRMDMNRT": -0.5, "IUDSOIA": 0.5,
         "URTH": 50.0, "EURUSD=X": 1.30, "GBPUSD=X": 1.55}
FIRST = {"SOFR": dt.date(2018, 4, 3), "ECBESTRVOLWGTTRMDMNRT": dt.date(2019, 10, 1)}


def business_days(a: dt.date, b: dt.date):
    d = a
    while d <= b:
        if d.weekday() < 5:
            yield d
        d += dt.timedelta(days=1)


def series_values(series: str, seed: int = 7) -> dict[dt.date, float]:
    rnd = random.Random(f"{seed}:{series}")
    x, out = LEVEL[series], {}
    price = series in sources.YAHOO_SYMBOLS
    for d in business_days(FIRST.get(series, START), END):
        if price:
            x *= math.exp(rnd.gauss(0.0002, 0.009 if series == "URTH" else 0.005))
        else:
            x = x + 0.002 * (LEVEL[series] + 1.5 - x) + rnd.gauss(0, 0.03)  # mean-reverting
        out[d] = round(x, 6 if price else 2)
    return out


def fred_csv(series: str, values: dict[dt.date, float]) -> bytes:
    lines = [f"observation_date,{series}"]
    for i, (d, v) in enumerate(sorted(values.items())):
        lines.append(f"{d.isoformat()},{'' if i % 97 == 50 else v}")  # FRED leaves holiday gaps empty
    return ("\n".join(lines) + "\n").encode()


def yahoo_json(symbol: str, values: dict[dt.date, float]) -> bytes:
    ts = [int(dt.datetime(d.year, d.month, d.day, 14, 30, tzinfo=dt.timezone.utc).timestamp()) for d in sorted(values)]
    vals = [values[d] for d in sorted(values)]
    doc = {"chart": {"error": None, "result": [{
        "meta": {"symbol": symbol, "gmtoffset": -18000, "exchangeTimezoneName": "America/New_York"},
        "timestamp": ts,
        "indicators": {"quote": [{"close": vals}], "adjclose": [{"adjclose": vals}]}}]}}
    return json.dumps(doc).encode()


def payloads(revise: bool = False):
    """Yield (source, series, payload). revise=True changes two DGS10 observations, as a FRED revision would."""
    for src, catalog in sources.SOURCES.items():
        for s in catalog:
            v = series_values(s)
            if revise and s == "DGS10":
                for d in sorted(v)[-3:-1]:
                    v[d] = round(v[d] + 0.05, 2)
            yield src, s, fred_csv(s, v) if src == "fred" else yahoo_json(s, v)
