"""Synthetic sources for the strategy factory tests (no database, no network).

A random walk whose next 1-minute return is driven by the current bar's taker-flow imbalance (planted edge for
C06 taker_flow_1m), plus index / premium klines, bookDepth snapshots, metrics rows and a short late tier.
"""
import numpy as np
import pandas as pd

from research.strategy_factory import sources as SRC


def make(start="2026-01-01", days=24, seed=1, beta=2.0, late_days=2, symbol="BTCUSDT"):
    rng = np.random.default_rng(seed)
    m = SRC.grid(start, pd.Timestamp(start) + pd.Timedelta(days=days - 1))
    n = len(m)
    flow = rng.uniform(-1, 1, n)
    r = np.r_[0.0, beta * flow[:-1]] + rng.normal(0, 3.0, n)          # bp
    close = 100.0 * np.exp(np.cumsum(r) / 1e4)
    spread = np.abs(rng.normal(0, 2.0, n)) / 1e4
    kl = pd.DataFrame(dict(open=np.r_[close[0], close[:-1]], high=close * (1 + spread + 1e-5),
                           low=close * (1 - spread - 1e-5), close=close, volume=100.0,
                           tbv=(flow + 1) / 2 * 100.0, count=rng.poisson(50, n).astype(float)), index=m)
    idx = pd.DataFrame(dict(close=close * (1 + rng.normal(0, 1e-5, n))), index=m)
    prem = pd.DataFrame(dict(close=rng.normal(0, 1e-4, n)), index=m)
    snaps = []
    for i in range(0, n, 2):
        t = int(m[i]) * SRC.MIN_US + 30_000_000
        snaps += [(t, -1.0, 0.0, rng.uniform(1e6, 2e6)), (t, 1.0, 0.0, rng.uniform(1e6, 2e6))]
    depth = SRC.depth_from_snapshots(pd.DataFrame(snaps, columns=["t_us", "pct", "depth", "notional"]), m)
    rows = [(int(m[i]) * SRC.MIN_US, 1e6 + rng.normal(0, 1e3)) for i in range(0, n, 5)]
    metrics = SRC.metrics_from_rows(pd.DataFrame(rows, columns=["t_us", "oi"]), m)
    src = dict(symbol=symbol, m=m, kl=kl, idx=idx, prem=prem, depth=depth, metrics=metrics)
    if symbol == "ETHUSDT":
        src["other"] = kl.copy()
    if late_days:
        lm = SRC.grid(pd.Timestamp(start) + pd.Timedelta(days=days), pd.Timestamp(start) + pd.Timedelta(days=days + late_days - 1))
        k = len(lm)
        lc = 100.0 * np.exp(np.cumsum(rng.normal(0, 3, k)) / 1e4)
        lkl = pd.DataFrame(dict(open=lc, high=lc * 1.0002, low=lc * 0.9998, close=lc, volume=100.0, tbv=50.0,
                                count=50.0), index=lm)
        coll = pd.DataFrame(dict(spread_rel=np.full(k, 0.2e-4), l5_imb=rng.uniform(-1, 1, k),
                                 micro_dev=rng.uniform(-0.5, 0.5, k), quotes=100.0), index=lm)
        src["late"] = dict(m=lm, kl=lkl, coll=coll)
    return src


def short_split(start="2026-01-01"):
    d = pd.Timestamp(start)
    f = lambda a, b: ((d + pd.Timedelta(days=a)).strftime("%Y-%m-%d"), (d + pd.Timedelta(days=b)).strftime("%Y-%m-%d"))  # noqa: E731
    return dict(discovery=f(0, 11), embargo_1=f(12, 12), validation=f(13, 17), embargo_2=f(18, 18), test=f(19, 23),
                forward=((d + pd.Timedelta(days=24)).strftime("%Y-%m-%d"), None))
