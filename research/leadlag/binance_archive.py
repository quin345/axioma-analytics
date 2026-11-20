"""Binance USD-M daily archives (data.binance.vision) for XAUUSDT, checksum-verified, cached.

Downloads are untrusted: they go to cache/binance_raw/ (their own folder), the SHA-256 is
checked against the published .CHECKSUM, and the CSV is read by pandas only (no code runs
from the archive). Parsed days are cached as parquet in cache/binance/.

aggTrades CSV (verified 2026-11-18 file):
    agg_trade_id, price, quantity, first_trade_id, last_trade_id, transact_time, is_buyer_maker
    transact_time is MILLISECONDS since the epoch (1794960000094 = 2026-11-18 00:00:00.094 UTC).
    is_buyer_maker = true means the buyer was the resting order, i.e. the TAKER SOLD.
bookDepth CSV: timestamp (UTC, 1 s resolution, ~every 30 s), percentage in
    {+-0.2, +-1, ..., +-5}, depth (cumulative base qty within that band), notional.
bookTicker is NOT archived for XAUUSDT, so L1 quotes come only from the live QuestDB feed.
"""
import hashlib
import io
import urllib.error
import urllib.request
import zipfile

import numpy as np
import pandas as pd

from .paths import CACHE_DIR

BASE = "https://data.binance.vision/data/futures/um/daily/{kind}/{sym}/{sym}-{kind}-{day}.zip"
RAW_DIR = CACHE_DIR / "binance_raw"
PARSED_DIR = CACHE_DIR / "binance"


class ArchiveMissing(FileNotFoundError):
    pass


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "research-client/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ArchiveMissing(url) from e
        raise


def fetch_zip(kind, day, sym="XAUUSDT"):
    """Path to the verified zip for one day (downloads it once)."""
    day = pd.Timestamp(day).date().isoformat()
    url = BASE.format(kind=kind, sym=sym, day=day)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    path = RAW_DIR / url.rsplit("/", 1)[1]
    if not path.exists():
        blob = _get(url)
        want = _get(url + ".CHECKSUM").decode("ascii", "replace").split()[0].lower()
        got = hashlib.sha256(blob).hexdigest()
        if got != want:
            raise ValueError(f"checksum mismatch for {path.name}")
        tmp = path.with_suffix(".part")
        tmp.write_bytes(blob)
        tmp.rename(path)
    return path


def _read_csv_from_zip(path, **kw):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"unexpected archive layout in {path.name}")
        with z.open(names[0]) as f:
            return pd.read_csv(io.BytesIO(f.read()), **kw)


def load_aggtrades_day(day, sym="XAUUSDT"):
    """One day of aggTrades: t_us, price, qty, n_fills, side (+1 taker buy, -1 taker sell), agg_id."""
    day = pd.Timestamp(day).date().isoformat()
    out = PARSED_DIR / f"{sym}-aggTrades-{day}.parquet"
    if out.exists():
        return pd.read_parquet(out)
    raw = _read_csv_from_zip(fetch_zip("aggTrades", day, sym),
                             dtype={"agg_trade_id": "int64", "price": "float64", "quantity": "float64",
                                    "first_trade_id": "int64", "last_trade_id": "int64",
                                    "transact_time": "int64", "is_buyer_maker": "string"})
    expect = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id",
              "transact_time", "is_buyer_maker"]
    if list(raw.columns) != expect:
        raise ValueError(f"aggTrades columns changed: {list(raw.columns)}")
    tt = raw["transact_time"].to_numpy()
    # Unit check: ms epochs for 2020-2100 are 1.5e12..4.1e12; us would be 1e15+.
    if not (1.5e12 < np.median(tt) < 4.2e12):
        raise ValueError("transact_time is not in milliseconds")
    maker = raw["is_buyer_maker"].str.lower().map({"true": True, "false": False})
    if maker.isna().any():
        raise ValueError("unparseable is_buyer_maker values")
    df = pd.DataFrame({
        "t_us": tt * 1000,
        "price": raw["price"].to_numpy(),
        "qty": raw["quantity"].to_numpy(),
        "n_fills": (raw["last_trade_id"] - raw["first_trade_id"] + 1).to_numpy().astype("int32"),
        "side": np.where(maker.to_numpy(dtype=bool), -1, 1).astype("int8"),
        "agg_id": raw["agg_trade_id"].to_numpy(),
    }).sort_values(["t_us", "agg_id"], kind="stable").reset_index(drop=True)
    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def load_bookdepth_day(day, sym="XAUUSDT"):
    """One day of bookDepth: t_us (snapshot time), pct, depth, notional."""
    day = pd.Timestamp(day).date().isoformat()
    out = PARSED_DIR / f"{sym}-bookDepth-{day}.parquet"
    if out.exists():
        return pd.read_parquet(out)
    raw = _read_csv_from_zip(fetch_zip("bookDepth", day, sym))
    if list(raw.columns) != ["timestamp", "percentage", "depth", "notional"]:
        raise ValueError(f"bookDepth columns changed: {list(raw.columns)}")
    ts = pd.to_datetime(raw["timestamp"], utc=True, format="%Y-%m-%d %H:%M:%S")
    # pandas >= 3 infers the datetime resolution (here seconds), so convert explicitly to us
    t_us = ts.dt.as_unit("us").astype("int64").to_numpy()
    if not (9.0e14 < np.median(t_us) < 4.2e15):
        raise ValueError("bookDepth time stamps are not in microseconds")
    df = pd.DataFrame({"t_us": t_us,
                       "pct": raw["percentage"].astype(float).to_numpy(),
                       "depth": raw["depth"].astype(float).to_numpy(),
                       "notional": raw["notional"].astype(float).to_numpy()})
    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def load_range(loader, start, end, skip_missing=True):
    parts, missing = [], []
    for d in pd.date_range(start, end, freq="D"):
        try:
            parts.append(loader(d))
        except ArchiveMissing:
            if not skip_missing:
                raise
            missing.append(d.date().isoformat())
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    return df, missing
