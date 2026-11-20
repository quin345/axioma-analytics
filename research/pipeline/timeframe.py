"""Timeframe presets: the bar size of a research table and every window derived from it.

Five presets share the same code path:

* `5m`: metrics_5m, 5-minute bars, 4-hour aggregation windows (the original screen);
* `1m`: metrics_1m, 1-minute bars, 1-hour aggregation windows;
* `15m`, `30m`, `1h`: metrics_15m / metrics_30m / metrics_1h, "4h features, wider blocks".

Per-bar counts (horizons, short returns, the 12-bar range, the embargo) stay the
same *in bars*. Every window that was 4 hours becomes 1 hour on the 1-minute
preset: the z-score window, the IC block, the POC window and the economics
signal window. The POC windows keep the 1/4, 1/2, 1 ratio of the longest one.

Rule for 15m / 30m / 1h (fixed before any metrics_15m / 30m / 1h row was screened):

* every aggregation / feature window is 4 hours: POC windows 60 / 120 / 240 min on
  all three;
* the rolling z-window is 4 hours in bars, floored at 12 bars so that `min_periods`
  (zwindow // 4) is 3: 16 bars = 4 h on 15m, but 12 bars = 6 h on 30m (4 h would be
  8 bars) and 12 bars = 12 h on 1h (4 h would be 4 bars);
* only the IC scoring block widens so that every block can hold at least
  `screen.MIN_BLOCK_OBS` = 12 bars: 4 h (16 bars) on 15m, 6 h (12 bars) on 30m,
  12 h (12 bars) on 1h. `MIN_BLOCK_OBS` is unchanged;
* horizons stay 1, 3, 6, 12 bars (15 min .. 3 h, 30 min .. 6 h, 1 h .. 12 h) and the
  embargo stays `max(horizons)` bars, so it is 3 h, 6 h and 12 h respectively.

So the 30m and 1h z-windows and blocks are 6 h and 12 h, not 4 h. These screens use the
same feed and days as 5m and 1m, so they are not independent evidence, and 30m / 1h
have few blocks on about 15 days of data.
"""
from dataclasses import dataclass
from typing import Tuple

import pandas as pd


@dataclass(frozen=True)
class Timeframe:
    key: str                          # "5m" / "1m" / "15m" / "30m" / "1h"
    slot_minutes: int                 # bar size
    table: str                        # source table in axioma.db
    poc_windows: Tuple[int, ...]      # VAP windows (minutes) turned into poc_dist_{w}; short -> long
    zwindow: int                      # rolling z-score window, bars (min_periods = zwindow // 4)
    block_hours: int                  # IC block length, hours
    horizons: Tuple[int, ...] = (1, 3, 6, 12)   # forward horizons, bars

    @property
    def slot(self):
        return pd.Timedelta(minutes=self.slot_minutes)

    @property
    def block(self):
        return pd.Timedelta(hours=self.block_hours)

    @property
    def embargo_bars(self):
        return max(self.horizons)

    @property
    def bars_per_year(self):
        return 252 * 24 * (60 // self.slot_minutes)   # 24h markets; slots are <= 60 min

    @property
    def poc_short(self):
        return self.poc_windows[0]

    @property
    def poc_long(self):
        return self.poc_windows[-1]

    @property
    def vap_columns(self):
        return [f"vap_{w}m_{k}" for w in self.poc_windows for k in ("poc", "va_low", "va_high")]

    def minutes(self, bars):
        return self.slot_minutes * int(bars)

    @property
    def slot_label(self):
        return span(self.slot_minutes)

    @property
    def window_label(self):
        return span(self.block_hours * 60)

    def to_dict(self):
        return {"key": self.key, "slot_minutes": self.slot_minutes, "table": self.table,
                "poc_windows": list(self.poc_windows), "zwindow_bars": self.zwindow,
                "block_hours": self.block_hours, "horizons_bars": list(self.horizons)}


def tag(minutes):
    """Short name suffix: 5 -> '5m', 60 -> '1h', 240 -> '4h'."""
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def span(minutes):
    """'5-minute', '1-hour', '4-hour'."""
    return f"{minutes // 60}-hour" if minutes % 60 == 0 else f"{minutes}-minute"


TF_5M = Timeframe("5m", 5, "metrics_5m", (60, 120, 240), zwindow=48, block_hours=4)
TF_1M = Timeframe("1m", 1, "metrics_1m", (15, 30, 60), zwindow=60, block_hours=1)
TF_15M = Timeframe("15m", 15, "metrics_15m", (60, 120, 240), zwindow=16, block_hours=4)
TF_30M = Timeframe("30m", 30, "metrics_30m", (60, 120, 240), zwindow=12, block_hours=6)   # 4 h = 8 bars, floored at 12
TF_1H = Timeframe("1h", 60, "metrics_1h", (60, 120, 240), zwindow=12, block_hours=12)     # 4 h = 4 bars, floored at 12
TIMEFRAMES = {t.key: t for t in (TF_5M, TF_1M, TF_15M, TF_30M, TF_1H)}


def get(key):
    try:
        return TIMEFRAMES[key]
    except KeyError:
        raise ValueError(f"unknown timeframe {key!r}; choose from {sorted(TIMEFRAMES)}") from None
