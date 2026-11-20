"""Binance USD-M archive types not covered by leadlag.binance_archive, cached in this package's cache.

Downloads are untrusted: each zip goes to cache/raw/ (its own folder), its SHA-256 is checked
against the published .CHECKSUM, and the CSV inside is read by pandas only. Parsed days are cached
as parquet in cache/parsed/. aggTrades and bookDepth are read through leadlag.binance_archive
(its cache: LEADLAG_CACHE, shared with the lead-lag study).

Layouts verified on the 2026-11-12 files (2026-11-20):
  metrics     create_time "YYYY-mm-dd HH:MM:SS" (UTC, 5-minute stamps; text, parsed explicitly and
              converted to microseconds, never relying on pandas' inferred resolution),
              sum_open_interest, sum_open_interest_value, count_toptrader_long_short_ratio,
              sum_toptrader_long_short_ratio, count_long_short_ratio, sum_taker_long_short_vol_ratio.
              Rows are not always in time order in the file; they are sorted here.
  *Klines 1m  open_time, close_time in MILLISECONDS (close_time = open_time + 59 999), open, high,
              low, close, volume, ... count = number of samples (premiumIndex 12 / minute, index and
              mark 60 / minute).
Funding rate: REST fapi/v1/fundingRate (fundingTime in ms), cached per request range.
"""
import hashlib
import io
import json
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import numpy as np
import pandas as pd

PKG_DIR = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("BINANCE1M_CACHE", "").strip() or PKG_DIR / "cache")
RAW_DIR = CACHE_DIR / "raw"
PARSED_DIR = CACHE_DIR / "parsed"
BASE = "https://data.binance.vision/data/futures/um/daily"
UA = {"User-Agent": "research-client/1.0"}
KLINE_KINDS = ("klines", "markPriceKlines", "indexPriceKlines", "premiumIndexKlines")
MS_LO, MS_HI = 1.5e12, 4.2e12            # ms epochs 2017..2100


class ArchiveMissing(FileNotFoundError):
    pass


def _get(url, timeout=120):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ArchiveMissing(url) from e
        raise


def _url(kind, day, sym, interval="1m"):
    if kind in KLINE_KINDS:
        return f"{BASE}/{kind}/{sym}/{interval}/{sym}-{interval}-{day}.zip"
    return f"{BASE}/{kind}/{sym}/{sym}-{kind}-{day}.zip"


def fetch_zip(kind, day, sym="XAUUSDT"):
    day = pd.Timestamp(day).date().isoformat()
    url = _url(kind, day, sym)
    d = RAW_DIR / kind
    d.mkdir(parents=True, exist_ok=True)
    path = d / url.rsplit("/", 1)[1]
    if not path.exists():
        blob = _get(url)
        want = _get(url + ".CHECKSUM").decode("ascii", "replace").split()[0].lower()
        if hashlib.sha256(blob).hexdigest() != want:
            raise ValueError(f"checksum mismatch for {path.name}")
        tmp = path.with_suffix(".part")
        tmp.write_bytes(blob)
        tmp.rename(path)
    return path


def read_csv_from_zip(path, **kw):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"unexpected archive layout in {pathlib.Path(path).name}")
        with z.open(names[0]) as f:
            return pd.read_csv(io.BytesIO(f.read()), **kw)


def text_utc_to_us(s, fmt="%Y-%m-%d %H:%M:%S"):
    """UTC text stamps -> int64 microseconds, whatever resolution pandas infers."""
    ts = pd.to_datetime(s, utc=True, format=fmt)
    out = ts.dt.as_unit("us").astype("int64").to_numpy()
    if len(out) and not (9.0e14 < np.median(out) < 4.2e15):
        raise ValueError("time stamps are not in microseconds after conversion")
    return out


def ms_to_us(x):
    x = np.asarray(x, dtype="int64")
    if len(x) and not (MS_LO < np.median(x) < MS_HI):
        raise ValueError("expected millisecond epochs")
    return x * 1000


METRIC_COLS = ["create_time", "symbol", "sum_open_interest", "sum_open_interest_value",
               "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
               "count_long_short_ratio", "sum_taker_long_short_vol_ratio"]


def parse_metrics(raw):
    if list(raw.columns) != METRIC_COLS:
        raise ValueError(f"metrics columns changed: {list(raw.columns)}")
    df = pd.DataFrame({"t_us": text_utc_to_us(raw["create_time"].astype(str)),
                       "oi": raw["sum_open_interest"].astype(float).to_numpy(),
                       "oi_value": raw["sum_open_interest_value"].astype(float).to_numpy(),
                       "top_ls_count": raw["count_toptrader_long_short_ratio"].astype(float).to_numpy(),
                       "top_ls_sum": raw["sum_toptrader_long_short_ratio"].astype(float).to_numpy(),
                       "ls_count": raw["count_long_short_ratio"].astype(float).to_numpy(),
                       "taker_ls_vol": raw["sum_taker_long_short_vol_ratio"].astype(float).to_numpy()})
    return df.sort_values("t_us", kind="stable").drop_duplicates("t_us", keep="last").reset_index(drop=True)


KLINE_COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
              "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore"]


def parse_klines(raw):
    if list(raw.columns) != KLINE_COLS:
        raise ValueError(f"kline columns changed: {list(raw.columns)}")
    o = ms_to_us(raw["open_time"].to_numpy())
    c = ms_to_us(raw["close_time"].to_numpy())
    if not np.all(c - o == 59_999_000):
        raise ValueError("kline close_time is not open_time + 59.999 s (not 1-minute klines?)")
    df = pd.DataFrame({"open_us": o, "close_us": c})
    for k in ("open", "high", "low", "close", "volume", "taker_buy_volume"):
        df[k] = raw[k].astype(float).to_numpy()
    df["count"] = raw["count"].astype("int64").to_numpy()
    return df.sort_values("open_us").reset_index(drop=True)


def _cached(kind, day, sym, parser):
    day = pd.Timestamp(day).date().isoformat()
    out = PARSED_DIR / f"{sym}-{kind}-{day}.parquet"
    if out.exists():
        return pd.read_parquet(out)
    df = parser(read_csv_from_zip(fetch_zip(kind, day, sym)))
    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def load_metrics_day(day, sym="XAUUSDT"):
    return _cached("metrics", day, sym, parse_metrics)


def load_klines_day(kind, day, sym="XAUUSDT"):
    return _cached(kind, day, sym, parse_klines)


def load_range(fn, start, end, *args):
    parts, missing = [], []
    for d in pd.date_range(pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize(), freq="D"):
        try:
            parts.append(fn(*args, d) if args else fn(d))
        except ArchiveMissing:
            missing.append(d.date().isoformat())
    return (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()), missing


def load_funding(start, end, sym="XAUUSDT"):
    """Funding prints (t_us, rate, mark) from the public REST endpoint, cached per range."""
    a = int(pd.Timestamp(start, tz="UTC").value // 1_000_000) if pd.Timestamp(start).tzinfo is None \
        else int(pd.Timestamp(start).value // 1_000_000)
    b = int(pd.Timestamp(end, tz="UTC").value // 1_000_000) if pd.Timestamp(end).tzinfo is None \
        else int(pd.Timestamp(end).value // 1_000_000)
    out = PARSED_DIR / f"{sym}-funding-{a}-{b}.parquet"
    if out.exists():
        return pd.read_parquet(out)
    q = urllib.parse.urlencode({"symbol": sym, "startTime": a, "endTime": b, "limit": 1000})
    rows = json.loads(_get(f"https://fapi.binance.com/fapi/v1/fundingRate?{q}", timeout=30))
    if not isinstance(rows, list):
        raise ValueError("unexpected funding response")
    df = pd.DataFrame({"t_us": ms_to_us([int(r["fundingTime"]) for r in rows]) if rows else np.array([], "int64"),
                       "rate": [float(r["fundingRate"]) for r in rows],
                       "mark": [float(r.get("markPrice") or "nan") for r in rows]})
    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df
