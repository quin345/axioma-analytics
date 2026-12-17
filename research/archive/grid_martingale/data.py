"""Inputs: Binance USD-M 1m klines and funding prints (PREREGISTRATION.md section 1).

Klines are read from the main checkout's parsed archive caches only (binance_wide, then strategy_factory; read-only,
never downloaded here). Funding: the cached binance_wide prints when they cover the window, else the public REST
endpoint (fapi/v1/fundingRate) cached under research/output/grid_martingale/cache (gitignored).
"""
from __future__ import annotations

import os
import pathlib

import numpy as np
import pandas as pd

from research.archive.grid_martingale import RESEARCH_DIR  # noqa: F401  (puts research/ on sys.path)
from research.strategy_factory import paths as SFP

MIN_US = 60_000_000
ARCHIVE_ANCHOR = "2025-12-08"
SYMBOLS = dict(XAUUSD="XAUUSDT", BTCUSD="BTCUSDT", ETHUSD="ETHUSDT")
OUT = pathlib.Path(os.environ.get("GM_OUTPUT", "").strip() or RESEARCH_DIR / "output" / "grid_martingale")


def kline_dirs():
    r = SFP.shared_root() / "research"
    return [r / "binance_wide" / "cache" / "parsed" / "klines",
            r / "strategy_factory" / "cache" / "archive" / "parsed" / "klines"]


def klines(sym: str, start: str, end: str) -> pd.DataFrame:
    """1m klines [start, end] UTC days, inclusive: columns minute, open, high, low, close. Raises if a period is
    missing from the caches (no download)."""
    from binance_wide import archive as A
    parts, missing = [], []
    # the caches were filled with periods(2025-12-08, ...): whole months as monthly files, the rest daily;
    # anchoring there gives the same file names for any sub-window
    for per in A.periods(ARCHIVE_ANCHOR, max(pd.Timestamp(end), pd.Timestamp("2026-11-19")).strftime("%Y-%m-%d")):
        name = f"{sym}-{per}.parquet"
        hit = next((d / name for d in kline_dirs() if (d / name).exists()), None)
        if hit is None:
            missing.append(per)
            continue
        parts.append(pd.read_parquet(hit, columns=["open_us", "open", "high", "low", "close"]))
    df = pd.concat(parts, ignore_index=True).drop_duplicates("open_us").sort_values("open_us")
    df["minute"] = (df["open_us"] // MIN_US).astype("int64")
    a = pd.Timestamp(start).value // 1000 // MIN_US
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000 // MIN_US
    df = df[(df["minute"] >= a) & (df["minute"] < b)].reset_index(drop=True)
    have = set(pd.to_datetime(df["minute"] * MIN_US, unit="us").dt.strftime("%Y-%m-%d"))
    days = pd.date_range(start, end, freq="D").strftime("%Y-%m-%d")
    lost = [d for d in days if d not in have and not (sym == "XAUUSDT" and d < "2025-12-11")]
    if lost:
        raise RuntimeError(f"{sym}: no cached klines for {len(lost)} days (first {lost[0]}); missing periods {missing[:3]}")
    return df[["minute", "open", "high", "low", "close"]]


def funding(sym: str, start: str, end: str) -> pd.DataFrame:
    """Funding prints (minute, rate) in [start, end]: union of the cached binance_wide files, topped up by REST."""
    import glob
    shared = SFP.shared_root() / "research" / "binance_wide" / "cache" / "parsed" / "funding"
    files = glob.glob(str(shared / f"{sym}-*.parquet")) + glob.glob(str(OUT / "cache" / "parsed" / "funding" / f"{sym}-*.parquet"))
    a = pd.Timestamp(start).value // 1000
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True) if files else pd.DataFrame(columns=["t_us", "rate"])
    covered = len(df) and df["t_us"].min() <= a + 8 * 3600 * 10 ** 6 and df["t_us"].max() >= b - 9 * 3600 * 10 ** 6
    if not covered:
        os.environ["BW_CACHE"] = str(OUT / "cache")
        from binance_wide import archive as A
        A.PARSED_DIR = OUT / "cache" / "parsed"
        df = pd.concat([df, A.load_funding(sym, start, end)], ignore_index=True)
    df = df.drop_duplicates("t_us").sort_values("t_us")
    df = df[(df["t_us"] >= a) & (df["t_us"] < b)]
    return pd.DataFrame(dict(minute=(df["t_us"] // MIN_US).astype("int64").to_numpy(), rate=df["rate"].to_numpy(float)))


def funding_by_bar(minute: np.ndarray, fund: pd.DataFrame) -> dict:
    """{bar index: rate}: each print at the first bar at or after its minute (a missing bar moves it later)."""
    idx = np.searchsorted(minute, fund["minute"].to_numpy())
    out = {}
    for i, r in zip(idx.tolist(), fund["rate"].tolist()):
        if i < len(minute):
            out[i] = out.get(i, 0.0) + r
    return out
