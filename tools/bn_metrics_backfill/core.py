"""Binance bulk-data backfill into Fabric SQL (public S3 store, no key).

Adding another bulk type (bookDepth, fundingRate) means adding one `BulkType` below and registering it in
`BULK_TYPES`: listing, download, checksum, planning, DDL, idempotent load and the CLI are all generic.

Idempotency: the table has PRIMARY KEY CLUSTERED (symbol, create_time) WITH (IGNORE_DUP_KEY = ON), like the other
market.* tables (docs/DATA_PLATFORM.md), so a replayed bulk insert drops the duplicates and the row count is
unchanged. No anti-join is needed.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

DATA_HOST = "https://data.binance.vision"
LIST_HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
SCRATCH = Path("/tmp/claude-0/-root-axioma-analytics/ebb35c09-a163-4bc8-be10-6160dc8ce190/scratchpad/bn_metrics")
TIMEOUT = 60
ATTEMPTS = 5


class ChecksumMismatch(RuntimeError):
    pass


@dataclass(frozen=True)
class Col:
    name: str
    sql: str                     # T-SQL type
    precision: Optional[int] = None   # DECIMAL precision / scale (None: not a decimal)
    scale: Optional[int] = None


@dataclass(frozen=True)
class BulkType:
    name: str                    # path segment in the bulk store, e.g. "metrics"
    table: str                   # schema-qualified Fabric table
    cols: tuple                  # CSV columns in file order
    pk: tuple = ("symbol", "create_time")
    market: str = "futures/um"
    period: str = "daily"

    def prefix(self, symbol: str) -> str:
        return f"data/{self.market}/{self.period}/{self.name}/{symbol}/"

    def key(self, symbol: str, day: dt.date) -> str:
        return f"{self.prefix(symbol)}{symbol}-{self.name}-{day.isoformat()}.zip"


def _dec(name, p, s):
    return Col(name, f"decimal({p},{s})", p, s)


# DECIMAL(38,16) for open interest and its value (files carry 16 decimals), DECIMAL(38,8) for the ratios (8 decimals).
METRICS = BulkType(
    name="metrics", table="market.bn_metrics_5m",
    cols=(Col("create_time", "datetime2(6)"), Col("symbol", "varchar(32)"),
          _dec("sum_open_interest", 38, 16), _dec("sum_open_interest_value", 38, 16),
          _dec("count_toptrader_long_short_ratio", 38, 8), _dec("sum_toptrader_long_short_ratio", 38, 8),
          _dec("count_long_short_ratio", 38, 8), _dec("sum_taker_long_short_vol_ratio", 38, 8)))
BULK_TYPES = {"metrics": METRICS}


# ---- DDL / SQL ---------------------------------------------------------------------------------------------

def columns(bt: BulkType) -> list:
    """Target column order used by the bulk copy (symbol first, loaded_at last)."""
    return ["symbol"] + [c.name for c in bt.cols if c.name != "symbol"] + ["loaded_at"]


def ddl(bt: BulkType) -> str:
    schema, table = bt.table.split(".")
    byname = {c.name: c for c in bt.cols}
    lines = [f"[{n}] {byname[n].sql}{' NOT NULL' if n in bt.pk else ' NULL'}" for n in columns(bt)[:-1]]
    lines.append("[loaded_at] datetime2(6) NOT NULL")
    lines.append(f"CONSTRAINT [pk_{table}] PRIMARY KEY CLUSTERED ({', '.join(f'[{k}]' for k in bt.pk)}) "
                 "WITH (IGNORE_DUP_KEY = ON)")
    body = ",\n  ".join(lines)
    return (f"IF OBJECT_ID(N'{bt.table}', N'U') IS NULL\n"
            f"CREATE TABLE [{schema}].[{table}] (\n  {body}\n) WITH (DATA_COMPRESSION = PAGE)")


def count_sql(bt: BulkType) -> str:
    return f"SELECT COUNT_BIG(*) FROM {bt.table} WHERE symbol = ?"


# ---- CSV ---------------------------------------------------------------------------------------------------

def parse_time(v: str) -> dt.datetime:
    if v.isdigit():                                    # some bulk types use epoch milliseconds
        return dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=int(v))
    return dt.datetime.strptime(v, "%Y-%m-%d %H:%M:%S")


def parse_csv(bt: BulkType, text: str) -> list:
    """Rows as dicts keyed by column name; DECIMAL columns parse to Decimal, empty cells to None, time to a naive
    UTC datetime. The header line is checked and skipped; a malformed row raises ValueError."""
    rows = []
    names = [c.name for c in bt.cols]
    for rec in csv.reader(io.StringIO(text)):
        if not rec:
            continue
        if rec[0].strip() == names[0]:
            if [x.strip() for x in rec] != names:
                raise ValueError(f"unexpected CSV header: {rec}")
            continue
        if len(rec) != len(names):
            raise ValueError(f"expected {len(names)} fields, got {len(rec)}: {rec}")
        row = {}
        for c, v in zip(bt.cols, rec):
            v = v.strip()
            if c.sql.startswith("datetime2"):
                row[c.name] = parse_time(v)
            elif c.scale is not None:
                row[c.name] = Decimal(v).quantize(Decimal(1).scaleb(-c.scale)) if v else None
            else:
                row[c.name] = v
        rows.append(row)
    return rows


# ---- checksum / zip ----------------------------------------------------------------------------------------

def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def expected_checksum(text: str) -> str:
    m = re.match(r"\s*([0-9a-fA-F]{64})\b", text)
    if not m:
        raise ValueError(f"unparseable CHECKSUM file: {text[:80]!r}")
    return m.group(1).lower()


def verify_zip(zip_path, checksum_text: str) -> None:
    exp, got = expected_checksum(checksum_text), sha256_file(zip_path)
    if exp != got:
        raise ChecksumMismatch(f"{Path(zip_path).name}: sha256 {got} != expected {exp}")


def read_zip_csv(zip_path) -> str:
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"{zip_path}: expected one csv, found {z.namelist()}")
        return z.read(names[0]).decode("utf-8")


# ---- network -----------------------------------------------------------------------------------------------

def fetch(url: str, *, timeout=TIMEOUT, attempts=ATTEMPTS, sleep=time.sleep, opener=urllib.request.urlopen) -> bytes:
    """GET with a timeout and exponential-backoff retry on network errors / 5xx / 429. Other 4xx raise at once."""
    for i in range(attempts):
        try:
            with opener(urllib.request.Request(url, headers={"User-Agent": "bn-metrics-backfill"}),
                        timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == attempts - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == attempts - 1:
                raise
        sleep(min(60, 2 ** (i + 1)))
    raise AssertionError("unreachable")


def list_days(bt: BulkType, symbol: str, fetcher: Callable[[str], bytes] = fetch) -> list:
    """Sorted dates that have a zip in the bulk store (S3 ListObjects, paginated with `marker`)."""
    prefix, marker, days = bt.prefix(symbol), "", []
    pat = re.compile(re.escape(f"{symbol}-{bt.name}-") + r"(\d{4}-\d{2}-\d{2})\.zip$")
    while True:
        q = {"prefix": prefix}
        if marker:
            q["marker"] = marker
        root = ET.fromstring(fetcher(f"{LIST_HOST}?{urllib.parse.urlencode(q)}"))
        ns = root.tag.partition("}")[0] + "}" if root.tag.startswith("{") else ""
        keys = [e.findtext(f"{ns}Key") for e in root.iter(f"{ns}Contents")]
        for k in keys:
            m = pat.search(k or "")
            if m:
                days.append(dt.date.fromisoformat(m.group(1)))
        if root.findtext(f"{ns}IsTruncated", "false") != "true" or not keys:
            return sorted(set(days))
        marker = keys[-1]


def _bad(zp, cs) -> bool:
    try:
        verify_zip(zp, cs)
        return False
    except ChecksumMismatch:
        return True


def download_verified(bt: BulkType, symbol: str, day: dt.date, scratch, fetcher=fetch) -> Path:
    """Download zip + CHECKSUM into scratch (reusing a cached zip that still verifies); raises ChecksumMismatch."""
    key = bt.key(symbol, day)
    d = Path(scratch) / bt.name / symbol
    d.mkdir(parents=True, exist_ok=True)
    zp = d / Path(key).name
    cs = fetcher(f"{DATA_HOST}/{key}.CHECKSUM").decode()
    if not zp.exists() or _bad(zp, cs):
        tmp = zp.with_suffix(".part")
        tmp.write_bytes(fetcher(f"{DATA_HOST}/{key}"))
        tmp.replace(zp)
    try:
        verify_zip(zp, cs)
    except ChecksumMismatch:
        zp.unlink(missing_ok=True)                    # never keep a corrupt file in the cache
        raise
    return zp


# ---- plan / run --------------------------------------------------------------------------------------------

@dataclass
class SymbolPlan:
    symbol: str
    available_from: Optional[dt.date] = None
    days: list = None          # dates in range that have files
    files: int = 0
    rows: int = 0
    first: Optional[dt.date] = None
    last: Optional[dt.date] = None
    ok: int = 0                # files whose checksum verified
    bad: list = None           # (day, message) checksum failures / download errors
    missing_listing: bool = False


def plan_symbol(bt, symbol, d_from, d_to, *, scratch, lister=None, downloader=None,
                log=print) -> SymbolPlan:
    lister, downloader = lister or list_days, downloader or download_verified
    p = SymbolPlan(symbol, days=[], bad=[])
    all_days = lister(bt, symbol)
    if not all_days:
        p.missing_listing = True
        return p
    p.available_from = all_days[0]
    p.days = [d for d in all_days if d_from <= d <= d_to]
    p.files = len(p.days)
    if p.days:
        p.first, p.last = p.days[0], p.days[-1]
    for d in p.days:
        try:
            zp = downloader(bt, symbol, d, scratch)
            p.ok += 1
            p.rows += len(parse_csv(bt, read_zip_csv(zp)))
        except ChecksumMismatch as e:
            p.bad.append((d, str(e)))
            log(f"[checksum] REFUSED {symbol} {d}: {e}")
        except urllib.error.HTTPError as e:
            p.bad.append((d, f"HTTP {e.code}"))
            log(f"[download] {symbol} {d}: HTTP {e.code}")
    return p


def arrow_table(bt: BulkType, rows: list, symbol: str, loaded_at: dt.datetime):
    import pyarrow as pa
    n = len(rows)
    arrays = {"symbol": pa.array([symbol] * n, pa.string()),
              "loaded_at": pa.array([loaded_at] * n, pa.timestamp("us"))}
    for c in bt.cols:
        if c.name == "symbol":
            continue
        vals = [r[c.name] for r in rows]
        arrays[c.name] = (pa.array(vals, pa.timestamp("us")) if c.sql.startswith("datetime2")
                          else pa.array(vals, pa.decimal128(c.precision, c.scale)))
    return pa.table({k: arrays[k] for k in columns(bt)})


def load_symbol(bt, symbol, days, fab, *, scratch, downloader=None, log=print) -> dict:
    """Verify + load each day. A checksum mismatch refuses that day (nothing of it is written)."""
    from tools.fabric_sink.db import retry
    downloader = downloader or download_verified
    before = int(fab.scalar(count_sql(bt), (symbol,)))
    sent, bad = 0, []
    for d in days:
        try:
            zp = downloader(bt, symbol, d, scratch)
        except ChecksumMismatch as e:
            bad.append((d, str(e)))
            log(f"[checksum] REFUSED {symbol} {d}: {e}")
            continue
        rows = [r for r in parse_csv(bt, read_zip_csv(zp)) if r["symbol"] == symbol]
        if not rows:
            continue
        tb = arrow_table(bt, rows, symbol, dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))

        def bulk(tb=tb):
            cur = fab.cursor()
            try:
                cur.bulkcopy_arrow(bt.table, tb, batch_size=0, timeout=0, column_mappings=columns(bt))
            finally:
                cur.close()
        retry(bulk, attempts=4, base=5.0, cap=60.0, log=log, what=f"{bt.table} {symbol} {d}")
        sent += len(rows)
    inserted = int(fab.scalar(count_sql(bt), (symbol,))) - before
    return {"symbol": symbol, "sent": sent, "inserted": inserted, "duplicate": sent - inserted, "bad": bad}
