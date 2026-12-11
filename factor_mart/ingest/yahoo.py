"""Yahoo Finance chart endpoint (v8), daily bars, full history.

Dates are taken in the exchange's own time zone (meta.gmtoffset), so a bar stamped 13:30 UTC is that exchange day.
The value loaded is the adjusted close; a bar without one falls back to the close (FX pairs have no adjustment)."""
import datetime as dt
import json
import time
import urllib.request

URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=max&interval=1d&events=div,split"


def fetch(symbol: str, timeout: float = 60, attempts: int = 4, sleep: float = 5.0) -> bytes:
    req = urllib.request.Request(URL.format(symbol=urllib.request.quote(symbol)),
                                 headers={"User-Agent": "Mozilla/5.0"})
    for i in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except (OSError, TimeoutError):
            if i == attempts - 1:
                raise
            time.sleep(sleep * (i + 1))
    raise RuntimeError("unreachable")


def parse(payload: bytes, symbol: str) -> dict[dt.date, float]:
    doc = json.loads(payload)
    err = doc.get("chart", {}).get("error")
    if err:
        raise ValueError(f"Yahoo error for {symbol}: {err}")
    res = doc["chart"]["result"][0]
    if res["meta"].get("symbol") != symbol:
        raise ValueError(f"Yahoo answered for {res['meta'].get('symbol')!r}, asked {symbol!r}")
    offset = dt.timedelta(seconds=res["meta"].get("gmtoffset", 0))
    ts = res.get("timestamp") or []
    closes = res["indicators"]["quote"][0]["close"]
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or [None] * len(ts)
    out: dict[dt.date, float] = {}
    for t, c, a in zip(ts, closes, adj):
        v = a if a is not None else c
        if v is None:
            continue
        day = (dt.datetime.fromtimestamp(t, dt.timezone.utc) + offset).date()
        out[day] = float(v)  # a duplicate day (intraday last bar) keeps the later value
    return out
