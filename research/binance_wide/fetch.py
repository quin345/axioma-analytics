"""Download and parse the Binance archives this study needs (economically: monthly files where
published, daily otherwise). Respects the tier guard: nothing on/after 2026-11-21 unless --tier
confirm.

    nice -n 10 python research/binance_wide/fetch.py --start 2025-12-01 --end 2026-11-19
"""
import argparse
import pathlib
import resource
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance_wide"

import pandas as pd   # noqa: E402

from . import archive as A    # noqa: E402
from .tiers import guard_day_inclusive   # noqa: E402

KLINE_SYMS = ("XAUUSDT", "XAGUSDT", "XPTUSDT", "PAXGUSDT", "XAUTUSDT", "BTCUSDT", "SPYUSDT", "QQQUSDT", "CLUSDT")
FUNDING_SYMS = ("XAUUSDT", "XAGUSDT", "PAXGUSDT", "XAUTUSDT")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2025-12-01")
    ap.add_argument("--end", required=True)
    ap.add_argument("--tier", default="proxy")
    ap.add_argument("--what", nargs="*", default=["klines", "funding", "metrics", "bookDepth", "aggTrades"])
    ap.add_argument("--max-mem-gb", type=float, default=8.0)
    ap.add_argument("--max-cache-gb", type=float, default=40.0)
    a = ap.parse_args(argv)
    cap = int(a.max_mem_gb * 2 ** 30)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    guard_day_inclusive(a.end, a.tier)
    if "klines" in a.what:
        for s in KLINE_SYMS:
            for k in A.KLINE_KINDS:
                df, miss = A.load_klines(k, s, a.start, a.end)
                log(f"{s} {k}: {len(df)} rows, missing {miss[:5]}{'...' if len(miss) > 5 else ''}")
    if "funding" in a.what:
        for s in FUNDING_SYMS:
            df = A.load_funding(s, a.start, a.end)
            log(f"{s} funding: {len(df)} prints")
    for kind in ("metrics", "bookDepth"):
        if kind in a.what:
            df, miss = A.load_daily_range(kind, "XAUUSDT", a.start, a.end)
            log(f"XAUUSDT {kind}: {len(df)} rows, missing {len(miss)} days {miss[:3]}")
    if "aggTrades" in a.what:
        for d in pd.date_range(max(pd.Timestamp(a.start), pd.Timestamp(A.ONBOARD["XAUUSDT"])), a.end, freq="D"):
            try:
                n = len(A.aggtrades_day("XAUUSDT", d))
            except A.ArchiveMissing:
                n = -1
            if d.day == 1 or n < 0:
                log(f"XAUUSDT aggTrades {d.date()}: {n}; cache {A.cache_size_gb():.2f} GB")
            if A.cache_size_gb() > a.max_cache_gb:
                raise SystemExit("cache limit reached")
    log(f"done; cache {A.cache_size_gb():.2f} GB")


if __name__ == "__main__":
    main()
