"""Spread history of the EXECUTION venue (cTrader spot quotes), for instances whose bars come from another venue.

The risk spread guard (risk.py: block an entry when the live quote spread > spread_guard_x_median x the
median spread of the last z-window of bars) compares a cTrader quote with a bar statistic. With
[data] source = "questdb_binance" the bars are Binance BTCUSDT (spread ~0.02 bp) and the quote is cTrader
BTCUSD (~0.85 bp): the bar median would block every entry. VenueSpread keeps the same statistic from the
venue's own quotes instead: per slot the median of the spot-quote spreads seen in the slot (one sample per
spot event), and median_48 = the median of the last `window` slot medians (the z-window, 48 at 5m), as
FeatureEngine.spread_median_48 does over bar spread_median. Until one slot has closed, the median of the
current slot's samples is used once it has MIN_SAMPLES (so the guard is live minutes after start-up).
Spreads are Open API price integers, like RiskContext.spread_median_48.
"""
from __future__ import annotations

from collections import deque
from statistics import median
from typing import Optional

MIN_SAMPLES = 20
NAN = float("nan")


class _Sym:
    def __init__(self, window: int):
        self.slot: Optional[int] = None
        self.cur: list = []
        self.done: deque = deque(maxlen=window)


class VenueSpread:
    def __init__(self, slot_ms: int, window: int):
        self.slot_ms = slot_ms
        self.window = window
        self._s: dict[int, _Sym] = {}

    def add(self, symbol_id: int, ts_ms: int, spread: int) -> None:
        if spread is None or spread <= 0:
            return
        st = self._s.setdefault(symbol_id, _Sym(self.window))
        slot = ts_ms // self.slot_ms
        if st.slot is not None and slot < st.slot:      # out-of-order quote: count it in the current slot
            slot = st.slot
        if st.slot is not None and slot != st.slot and st.cur:
            st.done.append(float(median(st.cur)))
            st.cur = []
        st.slot = slot
        st.cur.append(spread)

    def median_48(self, symbol_id: int) -> float:
        st = self._s.get(symbol_id)
        if st is None:
            return NAN
        if st.done:
            return float(median(st.done))
        return float(median(st.cur)) if len(st.cur) >= MIN_SAMPLES else NAN

    def slots(self, symbol_id: int) -> int:
        st = self._s.get(symbol_id)
        return len(st.done) if st else 0
