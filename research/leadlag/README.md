# Lead-lag and order flow: Binance XAUUSDT perpetual vs cTrader XAUUSD CFD

Does Binance's gold perpetual lead the CFD quotes that cTrader brokers stream into Kusto, and does
Binance order flow predict CFD returns beyond plain price lead-lag? Sub-second to 5-minute horizons
(the 1m/5m `cross_asset_lead` screen was not significant). Report: `research/output/leadlag/report.md`
(gitignored, like all of `research/output/`). Downloads and Kusto pulls are cached in `cache/` (gitignored).

## Run

```bash
# archive (Binance data.binance.vision aggTrades + bookDepth; available for every past day)
venv/bin/python research/leadlag/run.py --start 2026-11-05 --end 2026-11-19
# live QuestDB (bn_book_ticker / bn_agg_trade / bn_book_l2): true L1 mid + H-OF3/H-OF4
venv/bin/python research/leadlag/run.py --source questdb --broker icmarketssc \
    --start 2026-11-21 --end 2026-11-27 --out research/output/leadlag/live_icm
# tests (synthetic data with known lags; no network)
venv/bin/python -m unittest discover -s research/leadlag/tests -t research
```

Equivalent module form: `cd research && ../venv/bin/python -m leadlag.run ...`. Options: `--broker`
(acgmarkets | icmarketssc), `--dup-policy` (last | first | spread), `--control-day` (a day with both
brokers in Kusto), `--n-boot`, `--workers`, `--skip xcorr,hy,vecm,events,flow,control,gaps`,
`--max-mem-gb` (default 10; this host is the production server, so the run caps its own address space).
A full 15-day archive run takes ~30 min on 6 workers (flow scoring is two thirds of it).

## Clocks (read this before trusting a lag)

| Series | Clock | Notes |
| --- | --- | --- |
| CFD `agg_dom.timestamp` | broker (cTrader server) spot-event time, ms | The collector stamps each depth event with the *last spot event's* time (`data-mining-project/collector/main.py:50`), so ~2-4% of rows repeat a stamp with a new price. Three policies (`prep.clean_cfd`). No local receive time is recorded. |
| CFD `ingestion_time()` | Kusto | Batched, ~0.7 s median behind the stamp, hour-long outliers (replays). Used for stale-stamp filtering, a robustness variant and clock-offset bounds only. |
| Binance archive `transact_time` | Binance matching engine, ms | Verified ms from the file (`binance_archive.py`). |
| Binance live `ts` / `event_ts` / `recv_ts` | engine / stream push / this host (NTP) | recv - event ~7 ms median here. |

Lead-lag between two venues measured on two *different* servers' clocks cannot be distinguished from a
clock offset between those servers. The two-broker control (acgmarkets vs icmarketssc, same instrument)
measures that floor directly, and it is not small (see the report).

## Method

* **Joint session** (`prep.joint_intervals`): both venues quoting, no gap > 30 s, outside 21:50-23:10 UTC.
* **Binance price**: archive = touch-mid proxy from trades (last taker-buy price ~ ask, last taker-sell
  price ~ bid); live = `bn_book_ticker` mid. The live run measures the proxy's delay against the true mid.
* **xcorr.py**: previous-tick grids 0.1/0.25/1/5/30 s, lags +-60 s, hour-block bootstrap for every
  rho(k), the peak lag and the lead-lag ratio.
* **hy.py**: Hayashi-Yoshida lagged covariance on raw ticks; O(n log n) per lag through the telescoping
  identity (tested against brute force); peak lag and Huth-Abergel LLR with hour-block bootstrap.
* **vecm.py**: Johansen + VECM (restricted constant) per contiguous segment, Hasbrouck IS bounds,
  Gonzalo-Granger CS.
* **events.py**: response of each venue to > 2 / 3 bp 1 s moves on the other; t50/t90 catch-up times.
* **flow.py + hypotheses.py**: pre-registered hypotheses (price lead H-LL1; trade-flow imbalance H-OF1;
  large trades and sweeps H-OF2; L1 OFI H-OF3; multi-level OFI, depth imbalance, microprice H-OF4;
  archived bookDepth H-OF4a), scored on a 1 s grid against CFD returns 1 s..5 min with lagged Binance and CFD
  returns as controls: block rank IC, partial IC, OLS t with cluster-by-hour SE, BH + Holm, walk-forward by
  day, a taker sign strategy net of the observed spread with 0 / 250 ms / 1 s entry latency.
* **Side study**: CFD reopening gaps (daily break, weekend) vs Binance's move while the CFD was closed.

## What to add when more live data exists

`--source questdb` scores H-OF3/H-OF4 automatically once `bn_book_ticker` / `bn_book_l2` cover the
range. The walk-forward needs at least 4 days and the VECM needs segments of at least 2 h. See the report
for the recommended length.
