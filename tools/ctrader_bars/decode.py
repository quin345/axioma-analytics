"""Trendbar wire format -> plain OHLCV.

ProtoOATrendbar: low is an integer price, deltaOpen/deltaClose/deltaHigh are offsets from low in the same units,
volume is an integer tick count, utcTimestampInMinutes is the bar open time in minutes since epoch.
Prices on the wire are always price x 1e5, whatever the symbol's `digits` (same convention as
tools/ctrader_backfill/decode.py PRICE_SCALE). Checked live: XAUUSD.pro (digits 2) trades near 3,600, and
low / 1e5 gives that. Dividing by 10**digits gave values 1000x too large.
"""
from dataclasses import dataclass

MINUTE_MS = 60_000
PRICE_SCALE = 100_000


@dataclass(frozen=True)
class Bar:
    open_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: int


def price_of(raw):
    return round(raw / PRICE_SCALE, 5)


def decode_bar(tb):
    low = tb.low
    if low <= 0:
        raise ValueError(f"non-positive low {low}")
    return Bar(
        open_ms=int(tb.utcTimestampInMinutes) * MINUTE_MS,
        open=price_of(low + tb.deltaOpen),
        high=price_of(low + tb.deltaHigh),
        low=price_of(low),
        close=price_of(low + tb.deltaClose),
        volume=int(tb.volume),
    )
