"""D10: freeze a parquet extract of the sealed confirmation window's live inputs before the QuestDB
TTL (P9) removes them, and record checksums in the committed FROZEN_MANIFEST.json.

    # freeze 2026-11-21 00:00 UTC up to the last complete hour (run again later with a later --cut to
    # add the next span; each run writes new, immutable files and appends to the manifest)
    nice -n 10 venv/bin/python research/binance_wide/freeze_extract.py freeze --start 2026-11-21 \\
        --out /root/axioma-analytics/research/binance_wide/frozen
    venv/bin/python research/binance_wide/freeze_extract.py verify      # sha256 of every file vs the manifest

What is frozen (the confirm engines read no QuestDB table; these are the Binance live-collector
tables `binance_wide.live` / `leadlag.questdb` serve, and the CFD quotes, for the window start):
  bn_book_ticker, bn_agg_trade, bn_book_l2, bn_book_l5, bn_mark_price  (all collected symbols, raw
  loader contract: int64 microsecond t_us / e_us / r_us), bn_collector_event, and Kusto agg_dom
  quotes (icmarketssc/41, acgmarkets/136) in the leadlag.kusto layout.
Not frozen: Binance public archives (data.binance.vision, public), metrics_1m bars (SQLite,
permanent), ct_tick (ends 2026-11-20, permanent in Fabric). The data files live under a gitignored
path in the main checkout; only the manifest is committed. Source is QuestDB / Kusto read-only; the
manifest also records, per table, a row-count cross-check against Fabric for the hours Fabric holds.
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import sys
import time

import pandas as pd

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from common import fabric as F   # noqa: E402
from leadlag import kusto, questdb as Q   # noqa: E402

MANIFEST = HERE / "FROZEN_MANIFEST.json"
DEFAULT_OUT = pathlib.Path("/root/axioma-analytics/research/binance_wide/frozen")
TABLES = ("bn_book_ticker", "bn_agg_trade", "bn_book_l2", "bn_book_l5", "bn_mark_price")
KUSTO = (("icmarketssc", "41"), ("acgmarkets", "136"))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def stamp(t):
    return pd.Timestamp(t).strftime("%Y%m%dT%H%M")


def symbols(start, cut):
    d = Q.sql_csv(f"select distinct symbol from bn_agg_trade where ts >= '{pd.Timestamp(start).isoformat()}' "
                  f"and ts < '{pd.Timestamp(cut).isoformat()}'")
    return sorted(d["symbol"])


def write_hourly(path, parts_iter, tcol, fabric_limit_us):
    """Stream DataFrames into one parquet file; returns (rows, t_min, t_max, rows below fabric_limit_us)."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    w, n, lo, hi, below = None, 0, None, None, 0
    for d in parts_iter:
        if not len(d):
            continue
        tb = pa.Table.from_pandas(d, preserve_index=False)
        if w is None:
            w = pq.ParquetWriter(path, tb.schema, compression="zstd")
        w.write_table(tb)
        t = d[tcol]
        n += len(d)
        lo = int(t.min()) if lo is None else min(lo, int(t.min()))
        hi = int(t.max()) if hi is None else max(hi, int(t.max()))
        below += int((t < fabric_limit_us).sum())
    if w is not None:
        w.close()
    return n, lo, hi, below


def fabric_counts(table, symbol, start, limit):
    """Rows in Fabric for [start, limit) (None if the table is not in Fabric)."""
    if not F.table_exists(f"market.{table}"):
        return None
    q = f"SELECT COUNT_BIG(*) n FROM market.{F.ident(table)} WHERE ts >= {F.ts_literal(start)} AND ts < {F.ts_literal(limit)}"
    if symbol:
        q += f" AND symbol = {F.symbol_literal(symbol)}"
    return int(F.query(q).iloc[0]["n"])


def freeze(args):
    start = pd.Timestamp(args.start)
    cut = pd.Timestamp(args.cut) if args.cut else pd.Timestamp.now(tz="UTC").tz_localize(None).floor("h")
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    man = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {"files": []}
    f_max = F.query("SELECT MAX(ts) t FROM market.bn_book_ticker").iloc[0]["t"]
    fabric_limit = (pd.Timestamp(f_max) + pd.Timedelta(seconds=1)).floor("h")
    limit_us = int(fabric_limit.value // 1000)
    log(f"freeze {start} .. {cut}; Fabric bn_book_ticker complete below {fabric_limit}")
    syms = symbols(start, cut)
    log(f"symbols {syms}")
    jobs = [(t, s) for t in TABLES for s in syms] + [("bn_collector_event", None)]
    for table, sym in jobs:
        name = f"{table}_{sym or 'all'}_{stamp(start)}_{stamp(cut)}.parquet"
        path = out / name
        cols = Q._COLUMNS[table]
        hours = pd.date_range(start, cut, freq="1h", inclusive="left")
        it = (Q._fetch(table, cols, a, min(a + pd.Timedelta(hours=1), cut), sym, "questdb", missing_ok=True)
              for a in hours)
        n, lo, hi, below = write_hourly(path, it, "t_us", limit_us)
        if not n:
            log(f"{name}: no rows, skipped")
            continue
        fc = fabric_counts(table, sym, start, fabric_limit) if fabric_limit > start else None
        rec = {"file": name, "dataset": table, "symbol": sym, "source": "questdb (127.0.0.1:9000), read-only",
               "window_utc": [str(start), str(cut)], "rows": n, "t_us_min": lo, "t_us_max": hi,
               "sha256": sha256(path), "bytes": path.stat().st_size,
               "fabric_crosscheck": {"window_utc": [str(start), str(fabric_limit)], "questdb_rows": below,
                                     "fabric_rows": fc, "equal": (fc == below) if fc is not None else None},
               "frozen_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        man["files"] = [r for r in man["files"] if r["file"] != name] + [rec]
        log(f"{name}: {n} rows, crosscheck {rec['fabric_crosscheck']}")
    for broker, sid in KUSTO:
        name = f"kusto_agg_dom_{broker}_{sid}_{stamp(start)}_{stamp(cut)}.parquet"
        path = out / name
        df = kusto._pull(broker, sid, start.to_pydatetime(), cut.to_pydatetime())
        df = df[df["t_us"] > 946684800_000000].reset_index(drop=True)
        df.to_parquet(path, index=False, compression="zstd")
        rec = {"file": name, "dataset": f"kusto agg_dom {broker}/{sid}", "symbol": sid,
               "source": "Fabric Eventhouse dom_ctrader.agg_dom (KQL), read-only",
               "window_utc": [str(start), str(cut)], "rows": int(len(df)),
               "t_us_min": int(df["t_us"].min()) if len(df) else None,
               "t_us_max": int(df["t_us"].max()) if len(df) else None,
               "sha256": sha256(path), "bytes": path.stat().st_size, "fabric_crosscheck": None,
               "frozen_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        man["files"] = [r for r in man["files"] if r["file"] != name] + [rec]
        log(f"{name}: {len(df)} rows")
    man["files"].sort(key=lambda r: r["file"])
    man["note"] = ("Frozen under D10 (docs/DATA_PLATFORM.md section 11); see DEVIATION_fabric.md. Data files are "
                   "gitignored; this manifest is the committed record. Reproduce: freeze_extract.py freeze.")
    MANIFEST.write_text(json.dumps(man, indent=1) + "\n")
    F.close()
    log(f"manifest {MANIFEST}: {len(man['files'])} files")


def verify(args):
    out = pathlib.Path(args.out)
    man = json.loads(MANIFEST.read_text())
    bad = 0
    for r in man["files"]:
        p = out / r["file"]
        ok = p.exists() and sha256(p) == r["sha256"]
        bad += not ok
        print(("ok   " if ok else "FAIL ") + r["file"])
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--start", default="2026-11-21")
    f.add_argument("--cut", help="exclusive end (default: start of the current UTC hour)")
    f.add_argument("--out", default=str(DEFAULT_OUT))
    v = sub.add_parser("verify")
    v.add_argument("--out", default=str(DEFAULT_OUT))
    a = ap.parse_args(argv)
    if a.cmd == "freeze":
        return freeze(a)
    return verify(a)


if __name__ == "__main__":
    sys.exit(main())
