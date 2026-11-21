"""Archive source: the Binance / Kusto parquet caches written by research/* (parsed frames only; the raw
zips are the unparsed originals of the same data and are not loaded).

Downloads are untrusted: files are read with pyarrow only (no code is ever executed from them), and
this module never opens anything except `*.parquet`. Several caches hold the same day (the shared
lead-lag cache, the 1-minute study, the wide study; monthly and daily kline files): rows are de-duplicated
on the natural key (first file in priority order wins) so each fact is loaded once.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import functools
import hashlib
import os
import re
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .model import DAY, DayStat, Slice, floor_day, floor_month, next_month
from .schema import Col, arrow_schema
from .sources import Source

RESEARCH = Path(os.environ.get("FABRIC_RESEARCH_DIR", "/root/axioma-analytics/research"))
US_DAY = 86_400_000_000
KLINE_KINDS = {"klines": "klines", "markPriceKlines": "mark", "indexPriceKlines": "index",
               "premiumIndexKlines": "premium"}

_FILE = re.compile(r"^(?P<sym>[A-Z0-9]+)-(?P<rest>.+)\.parquet$")


@dataclasses.dataclass(frozen=True)
class FileRef:
    path: Path
    symbol: str
    kind: str = ""


@dataclasses.dataclass
class Spec:
    table: str
    description: str
    gran: str
    time_src: str                       # source column that carries the slice time
    time_to_us: Callable                # arrow array -> int64 microseconds array
    cols: list                          # (target, qtype, source_col)
    key: tuple                          # de-dup key (target names), excluding symbol/kind
    files: Callable                     # () -> list[FileRef] in priority order
    has_symbol: bool = True
    has_kind: bool = False
    time_col: str = "ts"
    pk: tuple = ()                      # PRIMARY KEY (target names; leads with symbol/kind, then time)
    sum_col: Optional[str] = None
    extra_us: dict = dataclasses.field(default_factory=dict)      # other timestamp columns {target: src}


def _us(a):
    return a


def _minutes(a):
    return pc.multiply(a, 60_000_000)


def _glob(root: Path, pattern: str):
    return sorted(root.glob(pattern)) if root.exists() else []


def _refs(paths, kind="", sym_re=_FILE):
    out = []
    for p in paths:
        m = sym_re.match(p.name)
        if m:
            out.append(FileRef(p, m.group("sym"), kind))
    return out


def _wide(sub):
    return _glob(RESEARCH / "binance_wide" / "cache" / "parsed" / sub, "*.parquet")


def files_aggtrades():
    ll = [p for p in _glob(RESEARCH / "leadlag" / "cache" / "binance", "*-aggTrades-*.parquet")]
    wide = _refs(_wide("aggTrades"))
    ll_refs = [FileRef(p, p.name.split("-")[0]) for p in ll]
    return wide + ll_refs


def files_bookdepth():
    ll = _glob(RESEARCH / "leadlag" / "cache" / "binance", "*-bookDepth-*.parquet")
    return _refs(_wide("bookDepth")) + [FileRef(p, p.name.split("-")[0]) for p in ll]


def files_klines():
    out = []
    for sub, kind in KLINE_KINDS.items():
        out += _refs(_wide(sub), kind)
    b1 = _glob(RESEARCH / "binance1m" / "cache" / "parsed", "*-premiumIndexKlines-*.parquet")
    out += [FileRef(p, p.name.split("-")[0], "premium") for p in b1]
    return out


def files_metrics():
    b1 = _glob(RESEARCH / "binance1m" / "cache" / "parsed", "*-metrics-*.parquet")
    return _refs(_wide("metrics")) + [FileRef(p, p.name.split("-")[0]) for p in b1]


def files_funding():
    b1 = _glob(RESEARCH / "binance1m" / "cache" / "parsed", "*-funding-*.parquet")
    return _refs(_wide("funding")) + [FileRef(p, p.name.split("-")[0]) for p in b1]


def files_minute_flow():
    return _refs(_wide("minute_flow"))


_KUSTO = re.compile(r"^(?P<sym>[a-z0-9]+_[0-9]+)_\d{4}-\d{2}-\d{2}\.parquet$")


def kusto_series():
    """{'acgmarkets_136': [FileRef,...]} from leadlag/cache/kusto (leadlag_copy/ holds identical copies)."""
    out = {}
    for p in _glob(RESEARCH / "leadlag" / "cache" / "kusto", "*.parquet"):
        m = _KUSTO.match(p.name)
        if m and p.stat().st_size > 0:
            out.setdefault(m.group("sym"), []).append(FileRef(p, m.group("sym")))
    return out


SPECS = {
    "binance_aggtrades": Spec(
        "binance_aggtrades", "Binance USD-M aggTrades (data.binance.vision), parsed by research/binance_wide/archive.py "
        "(side stored as parsed there)", "day", "t_us", _us,
        [("ts", "TIMESTAMP", "t_us"), ("price", "DOUBLE", "price"), ("qty", "DOUBLE", "qty"),
         ("n_fills", "INT", "n_fills"), ("side", "SHORT", "side"), ("agg_id", "LONG", "agg_id")],
        ("agg_id",), files_aggtrades, pk=("symbol", "ts", "agg_id"), sum_col="price"),
    "binance_bookdepth": Spec(
        "binance_bookdepth", "Binance USD-M bookDepth percentage-depth snapshots (~30 s cadence)", "month",
        "t_us", _us, [("ts", "TIMESTAMP", "t_us"), ("pct", "DOUBLE", "pct"), ("depth", "DOUBLE", "depth"),
                      ("notional", "DOUBLE", "notional")], ("ts", "pct"), files_bookdepth, pk=("symbol", "ts", "pct"), sum_col="notional"),
    "binance_klines": Spec(
        "binance_klines", "Binance USD-M 1m klines; kind = klines | mark | index | premium", "month",
        "open_us", _us,
        [("open_time", "TIMESTAMP", "open_us"), ("close_time", "TIMESTAMP", "close_us"),
         ("open", "DOUBLE", "open"), ("high", "DOUBLE", "high"), ("low", "DOUBLE", "low"),
         ("close", "DOUBLE", "close"), ("volume", "DOUBLE", "volume"),
         ("taker_buy_volume", "DOUBLE", "taker_buy_volume"), ("count", "LONG", "count")],
        ("open_time",), files_klines, pk=("symbol", "kind", "open_time"), has_kind=True, time_col="open_time", sum_col="close"),
    "binance_metrics": Spec(
        "binance_metrics", "Binance USD-M futures metrics (open interest, long/short ratios), 5 min", "month",
        "t_us", _us, [("ts", "TIMESTAMP", "t_us"), ("oi", "DOUBLE", "oi"), ("oi_value", "DOUBLE", "oi_value"),
                      ("top_ls_count", "DOUBLE", "top_ls_count"), ("top_ls_sum", "DOUBLE", "top_ls_sum"),
                      ("ls_count", "DOUBLE", "ls_count"), ("taker_ls_vol", "DOUBLE", "taker_ls_vol")],
        ("ts",), files_metrics, pk=("symbol", "ts"), sum_col="oi"),
    "binance_funding": Spec(
        "binance_funding", "Binance USD-M funding rate history (fapi/v1/fundingRate)", "month", "t_us", _us,
        [("ts", "TIMESTAMP", "t_us"), ("rate", "DOUBLE", "rate"), ("mark", "DOUBLE", "mark")],
        ("ts",), files_funding, pk=("symbol", "ts"), sum_col="rate"),
    "binance_minute_flow": Spec(
        "binance_minute_flow", "Research minute order-flow aggregates derived from XAUUSDT aggTrades and "
        "event windows (research/binance_wide); ts = minute start", "month", "m", _minutes,
        [("ts", "TIMESTAMP", "m"), ("n_buy", "LONG", "n_buy"), ("n_sell", "LONG", "n_sell"),
         ("ev_buy_n", "LONG", "ev_buy_n"), ("ev_sell_n", "LONG", "ev_sell_n"),
         ("ev_buy_size", "DOUBLE", "ev_buy_size"), ("ev_sell_size", "DOUBLE", "ev_sell_size"),
         ("big_signed", "DOUBLE", "big_signed"), ("sweep_signed", "DOUBLE", "sweep_signed"),
         ("qty", "DOUBLE", "qty")], ("ts",), files_minute_flow, pk=("symbol", "ts"), sum_col="qty"),
}


def kusto_spec(name: str, files) -> Spec:
    return Spec(
        f"kusto_{'agg_dom_' + name}", f"Kusto AggDom quote pull {name} (leadlag/cache/kusto): bid/ask per "
        "event; ts = quote time, ingest_ts = Kusto ingestion time", "day", "t_us", _us,
        [("ts", "TIMESTAMP", "t_us"), ("ingest_ts", "TIMESTAMP", "it_us"), ("seq", "LONG", "seq"),
         ("bid", "DOUBLE", "bid"), ("ask", "DOUBLE", "ask")], (), lambda f=files: f, has_symbol=False,
        pk=("ts", "ingest_ts", "seq"), sum_col="bid")


def all_specs() -> dict[str, Spec]:
    out = dict(SPECS)
    for name, files in sorted(kusto_series().items()):
        s = kusto_spec(name, files)
        out[s.table] = s
    return out


# --- reading -----------------------------------------------------------------------------------

@functools.lru_cache(maxsize=4)
def _read(path: str, cols: tuple) -> pa.Table:
    return pq.read_table(path, columns=list(cols))


def _periods(lo_us: int, hi_us: int, gran: str):
    """Slice starts (naive datetimes) covering [lo_us, hi_us]."""
    t = dt.datetime(1970, 1, 1) + dt.timedelta(microseconds=int(lo_us))
    end = dt.datetime(1970, 1, 1) + dt.timedelta(microseconds=int(hi_us))
    p = floor_month(t) if gran == "month" else floor_day(t)
    while p <= end:
        yield p
        p = next_month(p) if gran == "month" else p + DAY


class ArchiveSource(Source):
    def __init__(self, spec: Spec):
        self.spec = spec
        self.target = f"archive.{spec.table}"
        self.time_col = spec.time_col
        self.pk = tuple(spec.pk)
        self.sum_col = spec.sum_col
        self.source_label = "archive:" + spec.table
        self.description = spec.description
        self.gran = spec.gran
        self.group_cols = (("symbol",) if spec.has_symbol else ()) + (("kind",) if spec.has_kind else ())
        self._files = None
        self._index = None

    # -- schema ----------------------------------------------------------------------------------
    def describe(self) -> list[Col]:
        s = self.spec
        cols = []
        if s.has_symbol:
            syms = {f.symbol for f in self.files()}
            cols.append(Col("symbol", "SYMBOL", max([len(x) for x in syms] or [8])))
        if s.has_kind:
            cols.append(Col("kind", "SYMBOL", max(len(k) for k in KLINE_KINDS.values())))
        cols += [Col(t, q) for t, q, _ in s.cols]
        return cols

    def files(self) -> list[FileRef]:
        if self._files is None:
            self._files = [f for f in self.spec.files() if f.path.stat().st_size > 0]
        return self._files

    def _src_cols(self):
        return tuple(dict.fromkeys(src for _, _, src in self.spec.cols))

    def _time_us(self, tb: pa.Table):
        return self.spec.time_to_us(tb.column(self.spec.time_src))

    # -- planning --------------------------------------------------------------------------------
    def _build_index(self):
        """{(symbol, kind, period_start): [FileRef,...]} from each file's actual time range."""
        if self._index is not None:
            return self._index
        idx = {}
        for f in self.files():
            col = pq.read_table(f.path, columns=[self.spec.time_src]).column(0)
            if len(col) == 0:
                continue
            us = self.spec.time_to_us(col)
            lo, hi = pc.min(us).as_py(), pc.max(us).as_py()
            for p in _periods(lo, hi, self.gran):
                idx.setdefault((f.symbol if self.spec.has_symbol else "", f.kind, p), []).append(f)
        self._index = idx
        return idx

    @staticmethod
    def _sig(files) -> str:
        h = hashlib.sha1()
        for f in files:
            st = f.path.stat()
            h.update(f"{f.path}:{st.st_size}:{st.st_mtime_ns};".encode())
        return h.hexdigest()[:16]

    def _hi(self, p):
        return next_month(p) if self.gran == "month" else p + DAY

    def plan(self, until=None):
        out = []
        for (sym, kind, p), files in sorted(self._build_index().items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
            flt = ((("symbol", sym),) if self.spec.has_symbol else ()) + ((("kind", kind),) if self.spec.has_kind else ())
            out.append(Slice(self.target, p, self._hi(p), flt, None, self._sig(files)))
        return out

    # -- data ------------------------------------------------------------------------------------
    def fetch(self, sl: Slice) -> pa.Table:
        s = self.spec
        flt = dict(sl.filters)
        sym, kind = flt.get("symbol", ""), flt.get("kind", "")
        files = self._build_index()[(sym, kind, sl.lo)]
        lo_us = int((sl.lo - dt.datetime(1970, 1, 1)).total_seconds()) * 1_000_000
        hi_us = int((sl.hi - dt.datetime(1970, 1, 1)).total_seconds()) * 1_000_000
        parts, fidx = [], []
        for i, f in enumerate(files):
            tb = _read(str(f.path), self._src_cols())
            t_us = s.time_to_us(tb.column(s.time_src))
            mask = pc.and_(pc.greater_equal(t_us, lo_us), pc.less(t_us, hi_us))
            part = tb.filter(mask)
            if part.num_rows:
                parts.append(part)
                fidx.append(np.full(part.num_rows, i, dtype=np.int32))
        if not parts:
            return pa.Table.from_arrays([pa.array([], c.arrow_type()) for c in self.describe()],
                                        schema=arrow_schema(self.describe()))
        raw = pa.concat_tables(parts)
        arrays, names = [], []
        n = raw.num_rows
        if s.has_symbol:
            arrays.append(pa.array([sym] * n, pa.string()))
            names.append("symbol")
        if s.has_kind:
            arrays.append(pa.array([kind] * n, pa.string()))
            names.append("kind")
        for t, q, src in s.cols:
            a = raw.column(src).combine_chunks()
            if q == "TIMESTAMP":
                a = (s.time_to_us(a) if src == s.time_src else a).cast(pa.int64()).cast(pa.timestamp("us"))
            elif q == "SHORT":
                a = a.cast(pa.int16())
            elif q == "INT":
                a = a.cast(pa.int32())
            elif q == "LONG":
                a = a.cast(pa.int64())
            else:
                a = a.cast(pa.float64())
            arrays.append(a)
            names.append(t)
        out = pa.Table.from_arrays(arrays, names=names)
        out = dedupe(out, s.key, np.concatenate(fidx))
        return sort_by(out, self.time_col)

    # -- verify ----------------------------------------------------------------------------------
    def expected(self, until):
        acc: dict = {}
        for sl in self.plan():
            tb = self.fetch(sl)
            if tb.num_rows == 0:
                continue
            for k, st in day_stats(tb, self.time_col, self.sum_col, self.group_cols).items():
                if k in acc:
                    raise RuntimeError(f"day {k} produced by two slices")
                acc[k] = st
        return acc


def dedupe(tb: pa.Table, key: tuple, file_idx) -> pa.Table:
    """Drop rows whose `key` already came from an EARLIER file (priority order); repeats inside one file are
    kept (they are the source's own rows). `file_idx` = int array, the file each row came from."""
    if not key or file_idx is None or len(set(file_idx.tolist())) < 2:
        return tb
    import pandas as pd
    df = tb.select(list(key)).to_pandas()
    df["_f"] = file_idx
    first = df.groupby(list(key), sort=False)["_f"].transform("min")
    keep = (df["_f"] == first).to_numpy()
    return tb if keep.all() else tb.filter(pa.array(keep))


def sort_by(tb: pa.Table, col: str) -> pa.Table:
    idx = pc.sort_indices(tb.column(col))
    return tb.take(idx)


def day_stats(tb: pa.Table, time_col: str, sum_col, group_cols) -> dict:
    import pandas as pd
    t = tb.column(time_col).cast(pa.timestamp("us")).to_numpy(zero_copy_only=False)
    df = pd.DataFrame({"t": t})
    df["d"] = df["t"].dt.normalize().dt.date
    for g in group_cols:
        df[g] = tb.column(g).to_numpy(zero_copy_only=False)
    df["v"] = tb.column(sum_col).to_numpy(zero_copy_only=False) if sum_col else 0.0
    out = {}
    for key, g in df.groupby([*group_cols, "d"], sort=False):
        key = key if isinstance(key, tuple) else (key,)
        out[tuple(key)] = DayStat(len(g), g["t"].min().to_pydatetime(), g["t"].max().to_pydatetime(),
                                  float(g["v"].sum(skipna=True)))
    return out
