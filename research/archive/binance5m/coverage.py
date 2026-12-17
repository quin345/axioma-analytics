"""Coverage per UTC day and the underpowered rule of the pre-registration (hypotheses.py).

A UTC day is *full* for a symbol when it has ended (by the run's end time) and at least
FULL_DAY_MIN_BARS of its 288 five-minute bars have data. The screen ranks and confirms only when
every screened symbol has at least MIN_FULL_DAYS full days.
"""
from dataclasses import dataclass, field

import pandas as pd

from .hypotheses import FULL_DAY_MIN_BARS, MIN_FULL_DAYS

BARS_PER_DAY = 288


def daily(bars, end):
    """One row per (symbol, UTC day): bars_with_data, complete (the day ended by `end`), full."""
    cols = ["symbol", "day", "bars_with_data", "complete", "full"]
    if bars is None or bars.empty:
        return pd.DataFrame(columns=cols)
    end = pd.Timestamp(end)
    end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
    d = bars[bars["has_data"].astype(bool)].copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    d["day"] = pd.to_datetime(d["slot_start"], utc=True).dt.floor("D")
    out = d.groupby(["symbol_id", "day"]).size().rename("bars_with_data").reset_index()
    out = out.rename(columns=dict(symbol_id="symbol"))
    out["complete"] = out["day"] + pd.Timedelta(days=1) <= end
    out["full"] = out["complete"] & (out["bars_with_data"] >= FULL_DAY_MIN_BARS)
    return out[cols].sort_values(["symbol", "day"]).reset_index(drop=True)


@dataclass
class Power:
    ok: bool
    min_days: int
    symbols: list = field(default_factory=list)      # one dict per symbol
    ready_at: object = None                          # earliest UTC time every symbol can have min_days

    def notice(self):
        if self.ok:
            return f"powered: every symbol has >= {self.min_days} full UTC days"
        worst = min(s["full_days"] for s in self.symbols) if self.symbols else 0
        when = self.ready_at.strftime("%Y-%m-%d %H:%M UTC") if self.ready_at is not None else "unknown"
        per = ", ".join(f"{s['symbol']} {s['full_days']}" for s in self.symbols)
        return (f"UNDERPOWERED: {worst} full UTC days of {self.min_days} needed per symbol ({per}). "
                f"A real run does not rank or confirm. Earliest valid run, if collection stays complete: {when}.")


def power(day_table, symbols, end, min_days=MIN_FULL_DAYS):
    """The rule, per symbol, with a projection of when it is first met.

    Projection: today's UTC day counts if its bars so far are complete enough to still reach
    FULL_DAY_MIN_BARS; then one more full day per calendar day, no gaps assumed."""
    end = pd.Timestamp(end)
    end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
    today = end.floor("D")
    elapsed = int((end - today) / pd.Timedelta(minutes=5))
    rows, ready = [], []
    for sym in symbols:
        t = day_table[day_table["symbol"] == sym]
        full = int(t["full"].sum())
        today_bars = int(t.loc[t["day"] == today, "bars_with_data"].sum())
        today_ok = today_bars >= elapsed - (BARS_PER_DAY - FULL_DAY_MIN_BARS)
        need = max(0, min_days - full)
        if need == 0:
            at = None
        else:
            at = today + pd.Timedelta(days=need if today_ok else need + 1)
            ready.append(at)
        rows.append({"symbol": sym, "full_days": full, "needed": need,
                     "first_day": str(t["day"].min().date()) if len(t) else None,
                     "last_day": str(t["day"].max().date()) if len(t) else None,
                     "ready_at": at.strftime("%Y-%m-%dT%H:%MZ") if at is not None else None})
    ok = bool(rows) and all(r["needed"] == 0 for r in rows)
    return Power(ok=ok, min_days=min_days, symbols=rows, ready_at=max(ready) if ready else None)
