"""Lead-lag and order-flow study: Binance XAUUSDT perpetual vs cTrader XAUUSD CFD quotes.

Layout (see README.md in this folder for the method):

    paths.py            cache/output folders, .env parsing (no python-dotenv)
    kusto.py            CFD quotes from agg_dom (Fabric Eventhouse), cached to parquet per day
    binance_archive.py  data.binance.vision daily aggTrades / bookDepth, checksum-verified, cached
    questdb.py          live Binance tables (bn_*): local QuestDB (REST /exp) or Fabric market.bn_* (source=auto: Fabric when older than 44 h)
    prep.py             cleaning, stale-stamp policies, joint-session mask, grid sampling
    xcorr.py            grid cross-correlation with hour-block bootstrap
    hy.py               Hayashi-Yoshida lagged covariance on asynchronous ticks + LLR
    vecm.py             Johansen / VECM, Hasbrouck information share bounds, Gonzalo-Granger CS
    ofi.py              trade-flow imbalance, taker events/sweeps, CKS L1 OFI, multi-level OFI, depth
    events.py           event study of one venue's response to the other's large moves
    flow.py             H-OF scoring: block IC, partial IC, cluster-robust t, BH/Holm, walk-forward, economics
    hypotheses.py       the pre-registered hypothesis registry
    report.py           plots + research/output/leadlag/report.md
    run.py              CLI

All time stamps inside the package are int64 microseconds since the Unix epoch, UTC.
Lag sign convention everywhere: a POSITIVE lag means Binance LEADS the CFD.
"""
