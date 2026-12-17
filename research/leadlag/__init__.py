"""Shared loaders and statistics, first written for the lead-lag study (closed: research/archive/leadlag).

    paths.py            cache/output folders, .env parsing (no python-dotenv)
    kusto.py            CFD quotes from agg_dom (Fabric Eventhouse), cached to parquet per day
    binance_archive.py  data.binance.vision daily aggTrades / bookDepth, checksum-verified, cached
    questdb.py          live Binance tables (bn_*): local QuestDB (REST /exp) or Fabric market.bn_*
    prep.py             cleaning, stale-stamp policies, joint-session mask, grid sampling
    ofi.py              trade-flow imbalance, taker events/sweeps, CKS L1 OFI, multi-level OFI, depth
    flow.py             block IC, partial IC, cluster-robust t, BH/Holm, walk-forward, economics

Used by binance1m, binance5m, binance_wide and strategy_factory. The package name and the cache folder stay as they
were, because those studies and tools/fabric_sink read leadlag/cache. Time stamps are int64 microseconds, UTC.
"""
