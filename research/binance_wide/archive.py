"""Binance USD-M archives for many symbols (monthly where published, daily otherwise), cached.

Downloads are untrusted: each zip goes to cache/raw/<kind>/<sym>/ (its own folder), its SHA-256 is
checked against the published .CHECKSUM, and the CSV inside is read by pandas only (no code from the
archive ever runs). Parsed frames are cached as parquet in cache/parsed/. The cache root is
`BW_CACHE` (default: this package's cache/, gitignored). aggTrades/bookDepth days that already sit in
the shared lead-lag cache (LEADLAG_CACHE, read-only for this package) are reused from there.

Layouts and units (verified 2026-11-20 on the 2026-01 monthly and 2026-11-12 daily files; every
loader re-checks them and raises instead of guessing):
  *Klines 1m   open_time, close_time in MILLISECONDS (close_time = open_time + 59 999); some monthly
               files have no header row (handled: the header is checked, else the fixed column list
               is applied); count = trades (klines) or samples (index/mark/premium).
  aggTrades    transact_time MILLISECONDS; is_buyer_maker true = the TAKER SOLD.
  metrics      create_time text UTC "YYYY-mm-dd HH:MM:SS" (5-minute stamps), daily files only.
  bookDepth    timestamp text UTC (1 s resolution, ~30 s cadence), daily files only.
Text stamps are converted with an explicit .as_unit("us") (pandas 3 infers second resolution,
which silently broke integer conversions in an earlier study).
Funding: REST fapi/v1/fundingRate, paginated, cached per (symbol, range).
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

from binance1m import archive as b1    # parse_metrics, parse_klines checks, unit helpers

PKG_DIR = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("BW_CACHE", "").strip() or PKG_DIR / "cache")
RAW_DIR = CACHE_DIR / "raw"
PARSED_DIR = CACHE_DIR / "parsed"
SHARED_PARSED = pathlib.Path(os.environ.get("LEADLAG_CACHE", "").strip()
                             or PKG_DIR.parent / "leadlag" / "cache") / "binance"
BASE = "https://data.binance.vision/data/futures/um"
UA = {"User-Agent": "research-client/1.0"}
KLINE_KINDS = ("klines", "markPriceKlines", "indexPriceKlines", "premiumIndexKlines")
US = 1_000_000
DAY_US = 86_400 * US

# Onboard dates (first full UTC day) of the symbols this study uses.
ONBOARD = {"XAUUSDT": "2025-12-11", "XAGUSDT": "2026-01-07", "XPTUSDT": "2026-01-30",
           "PAXGUSDT": "2025-03-27", "XAUTUSDT": "2026-03-26", "BTCUSDT": "2019-09-08",
           "SPYUSDT": "2026-04-06", "QQQUSDT": "2026-04-06", "CLUSDT": "2026-04-01"}


class ArchiveMissing(FileNotFoundError):
    pass


def _get(url, timeout=300):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ArchiveMissing(url) from e
        raise


def url_for(kind, sym, period, interval="1m"):
    """period 'YYYY-MM' (monthly file) or 'YYYY-MM-DD' (daily file)."""
    freq = "monthly" if len(period) == 7 else "daily"
    if kind in KLINE_KINDS:
        return f"{BASE}/{freq}/{kind}/{sym}/{interval}/{sym}-{interval}-{period}.zip"
    return f"{BASE}/{freq}/{kind}/{sym}/{sym}-{kind}-{period}.zip"


def fetch(kind, sym, period):
    """Path of the checksum-verified zip (downloaded once into its own folder)."""
    url = url_for(kind, sym, period)
    d = RAW_DIR / kind / sym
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


def _csv_bytes(path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"unexpected archive layout in {pathlib.Path(path).name}")
        with z.open(names[0]) as f:
            return f.read()


def _read_with_header(blob, cols, **kw):
    """Read a CSV whose header row may be missing (older monthly files)."""
    first = blob[:200].split(b"\n", 1)[0].decode("ascii", "replace").strip().split(",")
    if first[0] == cols[0]:
        df = pd.read_csv(io.BytesIO(blob), **kw)
        if list(df.columns) != list(cols):
            raise ValueError(f"columns changed: {list(df.columns)}")
        return df
    if not first[0].lstrip("-").isdigit():
        raise ValueError(f"unexpected header {first[:3]}")
    return pd.read_csv(io.BytesIO(blob), header=None, names=list(cols), **kw)


# --- periods ---------------------------------------------------------------------------------

def periods(start, end, last_monthly="2026-10"):
    """Monthly periods fully inside [start, end] up to `last_monthly`, daily for the rest."""
    s, e = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    out = []
    d = s
    while d <= e:
        m = d.strftime("%Y-%m")
        m_end = (d + pd.offsets.MonthEnd(0)).normalize()
        if d.day == 1 and m_end <= e and m <= last_monthly:
            out.append(m)
            d = m_end + pd.Timedelta(days=1)
        else:
            out.append(d.strftime("%Y-%m-%d"))
            d += pd.Timedelta(days=1)
    return out


def _day_range(period):
    if len(period) == 10:
        return [period]
    a = pd.Timestamp(period + "-01")
    return [x.strftime("%Y-%m-%d") for x in pd.date_range(a, a + pd.offsets.MonthEnd(0), freq="D")]


# --- klines -------------------------------------------------------------------------------------

def parse_klines(blob):
    raw = _read_with_header(blob, b1.KLINE_COLS)
    return b1.parse_klines(raw)


def load_klines(kind, sym, start, end):
    """1-minute klines (open_us, close_us, open, high, low, close, volume, taker_buy_volume, count)
    covering [start, end] (UTC days). Missing periods are skipped and returned in `missing`."""
    parts, missing = [], []
    for p in periods(max(pd.Timestamp(start), pd.Timestamp(ONBOARD.get(sym, start))), end):
        out = PARSED_DIR / kind / f"{sym}-{p}.parquet"
        if out.exists():
            parts.append(pd.read_parquet(out))
            continue
        try:
            df = parse_klines(_csv_bytes(fetch(kind, sym, p)))
        except ArchiveMissing:
            missing.append(p)
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(out, index=False)
        parts.append(df)
    if not parts:
        return pd.DataFrame(columns=["open_us", "close_us", "open", "high", "low", "close", "volume",
                                     "taker_buy_volume", "count"]), missing
    df = pd.concat(parts, ignore_index=True).drop_duplicates("open_us").sort_values("open_us")
    a = pd.Timestamp(start).value // 1000
    b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000
    return df[(df["open_us"] >= a) & (df["open_us"] < b)].reset_index(drop=True), missing


# --- aggTrades -----------------------------------------------------------------------------------

AGG_COLS = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id", "transact_time",
            "is_buyer_maker"]


def parse_aggtrades(blob):
    raw = _read_with_header(blob, AGG_COLS, dtype={"agg_trade_id": "int64", "price": "float64",
                                                   "quantity": "float64", "first_trade_id": "int64",
                                                   "last_trade_id": "int64", "transact_time": "int64",
                                                   "is_buyer_maker": "string"})
    tt = raw["transact_time"].to_numpy()
    if len(tt) and not (b1.MS_LO < np.median(tt) < b1.MS_HI):
        raise ValueError("aggTrades transact_time is not in milliseconds")
    maker = raw["is_buyer_maker"].str.lower().map({"true": True, "false": False})
    if maker.isna().any():
        raise ValueError("unparseable is_buyer_maker values")
    df = pd.DataFrame({"t_us": tt * 1000, "price": raw["price"].to_numpy(),
                       "qty": raw["quantity"].to_numpy(),
                       "n_fills": (raw["last_trade_id"] - raw["first_trade_id"] + 1).to_numpy().astype("int32"),
                       "side": np.where(maker.to_numpy(dtype=bool), -1, 1).astype("int8"),
                       "agg_id": raw["agg_trade_id"].to_numpy()})
    return df.sort_values(["t_us", "agg_id"], kind="stable").reset_index(drop=True)


def aggtrades_day(sym, day):
    """One UTC day of aggTrades in the lead-lag layout (t_us, price, qty, n_fills, side, agg_id).

    Order of sources: shared lead-lag parquet, this package's parquet, the month's zip (split into
    days once), the daily zip."""
    day = pd.Timestamp(day).strftime("%Y-%m-%d")
    for p in (SHARED_PARSED / f"{sym}-aggTrades-{day}.parquet", PARSED_DIR / "aggTrades" / f"{sym}-{day}.parquet"):
        if p.exists():
            return pd.read_parquet(p)
    month = day[:7]
    if month <= "2026-10":
        try:
            _split_month(sym, month)
        except ArchiveMissing:
            pass
        p = PARSED_DIR / "aggTrades" / f"{sym}-{day}.parquet"
        if p.exists():
            return pd.read_parquet(p)
    df = parse_aggtrades(_csv_bytes(fetch("aggTrades", sym, day)))
    out = PARSED_DIR / "aggTrades" / f"{sym}-{day}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def _split_month(sym, month):
    marker = PARSED_DIR / "aggTrades" / f"{sym}-{month}.done"
    if marker.exists():
        return
    df = parse_aggtrades(_csv_bytes(fetch("aggTrades", sym, month)))
    out = PARSED_DIR / "aggTrades"
    out.mkdir(parents=True, exist_ok=True)
    day = df["t_us"].to_numpy() // DAY_US
    for d in np.unique(day):
        name = pd.Timestamp(int(d) * DAY_US, unit="us").strftime("%Y-%m-%d")
        df[day == d].reset_index(drop=True).to_parquet(out / f"{sym}-{name}.parquet", index=False)
    marker.write_text(str(len(df)))
    # the zip is no longer needed once split (keeps the cache small)
    z = RAW_DIR / "aggTrades" / sym / f"{sym}-aggTrades-{month}.zip"
    if z.exists():
        z.unlink()


# --- metrics / bookDepth (daily only) --------------------------------------------------------------

def _daily(kind, sym, day, parser):
    day = pd.Timestamp(day).strftime("%Y-%m-%d")
    out = PARSED_DIR / kind / f"{sym}-{day}.parquet"
    if out.exists():
        return pd.read_parquet(out)
    df = parser(_csv_bytes(fetch(kind, sym, day)))
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def _parse_metrics(blob):
    return b1.parse_metrics(pd.read_csv(io.BytesIO(blob)))


def _parse_bookdepth(blob):
    raw = pd.read_csv(io.BytesIO(blob))
    if list(raw.columns) != ["timestamp", "percentage", "depth", "notional"]:
        raise ValueError(f"bookDepth columns changed: {list(raw.columns)}")
    return pd.DataFrame({"t_us": b1.text_utc_to_us(raw["timestamp"].astype(str)),
                         "pct": raw["percentage"].astype(float).to_numpy(),
                         "depth": raw["depth"].astype(float).to_numpy(),
                         "notional": raw["notional"].astype(float).to_numpy()})


def load_daily_range(kind, sym, start, end):
    parser = {"metrics": _parse_metrics, "bookDepth": _parse_bookdepth}[kind]
    parts, missing = [], []
    s = max(pd.Timestamp(start), pd.Timestamp(ONBOARD.get(sym, start)))
    for d in pd.date_range(s, pd.Timestamp(end), freq="D"):
        try:
            parts.append(_daily(kind, sym, d, parser))
        except ArchiveMissing:
            missing.append(d.strftime("%Y-%m-%d"))
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["t_us"])
    if len(df):
        df = df.sort_values("t_us", kind="stable").reset_index(drop=True)
    return df, missing


# --- funding (REST) ---------------------------------------------------------------------------------

def load_funding(sym, start, end):
    """Funding prints (t_us = fundingTime, rate, mark) in [start, end + 1 day), paginated."""
    a = int(pd.Timestamp(start, tz="UTC").value // 1_000_000)
    b = int((pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000)
    out = PARSED_DIR / "funding" / f"{sym}-{a}-{b}.parquet"
    if out.exists():
        return pd.read_parquet(out)
    rows, cur = [], a
    while cur < b:
        q = urllib.parse.urlencode({"symbol": sym, "startTime": cur, "endTime": b, "limit": 1000})
        r = json.loads(_get(f"https://fapi.binance.com/fapi/v1/fundingRate?{q}", timeout=60))
        if not isinstance(r, list):
            raise ValueError("unexpected funding response")
        if not r:
            break
        rows += r
        nxt = int(r[-1]["fundingTime"]) + 1
        if nxt <= cur or len(r) < 1000:
            break
        cur = nxt
    df = pd.DataFrame({"t_us": b1.ms_to_us([int(x["fundingTime"]) for x in rows]) if rows else np.array([], "int64"),
                       "rate": [float(x["fundingRate"]) for x in rows],
                       "mark": [float(x.get("markPrice") or "nan") for x in rows]})
    df = df.drop_duplicates("t_us").sort_values("t_us").reset_index(drop=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    return df


def cache_size_gb():
    tot = 0
    for p in CACHE_DIR.rglob("*"):
        if p.is_file():
            tot += p.stat().st_size
    return tot / 2 ** 30
