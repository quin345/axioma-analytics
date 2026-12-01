"""Loads the study inputs from Fabric SQL and caches them as parquet under research/output/macro_factors/cache.

Bars: bars.ctrader_ohlcv (acgmarkets 49208255, XAUUSD, periods H1 / D1 / M1), close time = open + period.
Macro: market.us_treasury_10y (DGS10, yield_pct), market.vix_index (VIXCLS, close).
Read-only (SELECT only). Connection settings come from the repo .env via tools.fabric_sink.config.
"""
import pathlib

import pandas as pd

REPO = pathlib.Path(__file__).resolve().parents[2]
CACHE = REPO / "research" / "output" / "macro_factors" / "cache"
BROKER, ACCOUNT, SYMBOL = "acgmarkets", 49208255, "XAUUSD"


def _fetch(fab, name):
    p = CACHE / f"{name}.parquet"
    if p.exists():
        return pd.read_parquet(p)
    if name.startswith("bars_"):
        period = name.split("_", 1)[1]
        rows = fab.query(
            "SELECT ts, [open], high, low, [close], volume FROM bars.ctrader_ohlcv "
            "WHERE broker=? AND account=? AND symbol=? AND period=? ORDER BY ts",
            (BROKER, ACCOUNT, SYMBOL, period))
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        df["ts"] = pd.to_datetime(df["ts"])
    elif name == "dgs10":
        rows = fab.query("SELECT obs_date, [yield_pct] FROM market.us_treasury_10y ORDER BY obs_date")
        df = pd.DataFrame(rows, columns=["obs_date", "value"])
    elif name == "vix":
        rows = fab.query("SELECT obs_date, [close] FROM market.vix_index ORDER BY obs_date")
        df = pd.DataFrame(rows, columns=["obs_date", "value"])
    else:
        raise KeyError(name)
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p)
    return df


def load_inputs(refresh=False):
    """-> dict with 'H1', 'D1', 'M1' bar frames (ts = open time, UTC naive), 'dgs10' and 'vix' (obs_date, value)."""
    if refresh:
        for f in CACHE.glob("*.parquet") if CACHE.exists() else []:
            f.unlink()
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    fab = Fabric(load_config())
    try:
        out = {p: _fetch(fab, f"bars_{p}") for p in ("H1", "D1", "M1")}
        out["dgs10"] = _fetch(fab, "dgs10")
        out["vix"] = _fetch(fab, "vix")
    finally:
        fab.close()
    for k in ("dgs10", "vix"):
        out[k]["obs_date"] = pd.to_datetime(out[k]["obs_date"])
    return out
