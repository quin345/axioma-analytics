"""Shared data model: a load Slice, the per-day statistics used by load/verify, text analysis."""
from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Optional

import pyarrow as pa
import pyarrow.compute as pc

DAY = dt.timedelta(days=1)
HOUR = dt.timedelta(hours=1)
EPOCH = dt.datetime(1970, 1, 1)


def parse_ts(s) -> dt.datetime:
    """QuestDB/ISO text ('2026-11-10T00:00:00.118000Z', '2026-11-10') -> naive UTC datetime."""
    if isinstance(s, dt.datetime):
        return s.replace(tzinfo=None)
    s = s.strip().rstrip("Z")
    if "." in s:
        head, frac = s.split(".")
        s = f"{head}.{(frac + '000000')[:6]}"
    return dt.datetime.fromisoformat(s)


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def floor_hour(t: dt.datetime) -> dt.datetime:
    return t.replace(minute=0, second=0, microsecond=0)


def floor_day(t: dt.datetime) -> dt.datetime:
    return t.replace(hour=0, minute=0, second=0, microsecond=0)


def floor_month(t: dt.datetime) -> dt.datetime:
    return floor_day(t).replace(day=1)


def next_month(t: dt.datetime) -> dt.datetime:
    return (t.replace(day=1) + dt.timedelta(days=32)).replace(day=1)


@dataclasses.dataclass(frozen=True)
class Slice:
    """One idempotent load unit: target rows with lo <= time_col < hi (and `filters` equal) are replaced.
    lo/hi None = whole-table snapshot."""
    target: str                                  # 'market.ct_tick'
    lo: Optional[dt.datetime]
    hi: Optional[dt.datetime]
    filters: tuple = ()                          # (('symbol','XAUUSDT'), ('kind','klines'))
    rows_source: Optional[int] = None            # known at plan time for QuestDB, else set after fetch
    sig: str = ""                                # source signature (files) for staleness

    @property
    def key(self) -> str:
        f = ",".join(f"{k}={v}" for k, v in self.filters)
        return f"{iso(self.lo) if self.lo else '-'}|{iso(self.hi) if self.hi else '-'}|{f}"

    @classmethod
    def from_key(cls, target: str, key: str, rows_source=None, sig: str = "") -> "Slice":
        """Inverse of `key` (used to replay the slices recorded in meta.load_log)."""
        lo, hi, f = key.split("|", 2)
        flt = tuple(tuple(p.split("=", 1)) for p in f.split(",") if p)
        return cls(target, parse_ts(lo) if lo != "-" else None, parse_ts(hi) if hi != "-" else None, flt,
                   rows_source, sig)

    def label(self) -> str:
        f = " ".join(str(v) for _, v in self.filters)
        span = f"{self.lo:%Y-%m-%d %H:%M}->{self.hi:%m-%d %H:%M}" if self.lo else "snapshot"
        return f"{self.target} {f} {span}".replace("  ", " ")


@dataclasses.dataclass
class DayStat:
    n: int
    tmin: Optional[dt.datetime]
    tmax: Optional[dt.datetime]
    total: Optional[float]                       # sum of the table's checksum column


def close(a, b, rel=1e-9) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=rel, abs_tol=1e-6)


def analyze_text(arr) -> tuple[int, bool]:
    """(max length in chars, needs_unicode) of a string array/chunked array. The database collation is
    SQL_Latin1_General_CP1_CI_AS, so varchar holds cp1252 only: any other character needs nvarchar."""
    if isinstance(arr, pa.ChunkedArray):
        arr = arr.combine_chunks()
    if len(arr) == 0:
        return 0, False
    n = pc.max(pc.utf8_length(arr)).as_py() or 0
    uni = False
    for v in pc.unique(arr).to_pylist():
        if v is None:
            continue
        try:
            v.encode("cp1252")
        except UnicodeEncodeError:
            uni = True
            break
    return int(n), uni
