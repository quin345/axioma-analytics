# Physical model

How the logical entities in [LOGICAL.md](LOGICAL.md) are stored, keyed, partitioned, retained and loaded. Every table and column
is listed in [PHYSICAL_CATALOG.md](PHYSICAL_CATALOG.md) (generated, with row counts). This file holds the design decisions and
the load paths. The reasoning behind the main decisions is in `docs/DATA_PLATFORM.md` (§3.2 Fabric landing, §3.3 QuestDB,
§4 stream and table map).

## Engines and roles

| Engine | Role | Retention | Holds |
| --- | --- | --- | --- |
| QuestDB (local host) | Hot store for live trading and the last hours of market data | 47 hours (time-to-live on the market tables, hourly partitions) | `ct_depth`, `ct_spot`, `bn_*`, `at_*`, `dp_*` |
| Fabric SQL database `axioma-research` | Durable research store; mirrored to OneLake | permanent | schemas `market`, `bars`, `trading`, `archive`, `meta` |
| SQLite `webapp/data/axioma.db` | Record store of the web app and the flat export | permanent, local | `metrics_*`, volume profiles, symbol mapping, schema version |
| SQLite embeddings store | News documents and vectors | permanent, local | `symbols`, `documents`, `document_symbols`, `embeddings` |
| Bot journals (SQLite, one per bot) | The bots' own record, source of the trading warehouse | permanent, local | mirrored into `trading.at_*` |
| NATS JetStream | Event bus between collectors, writers and the shipper | per-stream retention | not a table store |
| Kusto (Eventhouse) | History only, no new rows since 2026-11-23 | n/a | `agg_dom`, copied into Fabric `market.ct_depth` |

## Fabric design rules

1. **Rowstore with a natural-key primary key.** Fabric mirrors rowstore tables with a PRIMARY KEY (and heaps) to OneLake;
   clustered columnstore tables are not mirrored, so none is used.
2. **Idempotent loads.** Event and bar tables use `PRIMARY KEY CLUSTERED (...) WITH (IGNORE_DUP_KEY = ON)`, so a replay or a
   retry drops duplicates instead of failing or duplicating.
3. **Compression.** `DATA_COMPRESSION = PAGE` on the large tables.
4. **Bulk loading.** Data is loaded with the driver's Arrow bulk copy (`bulkcopy_arrow`) in large batches, with retry on
   transient errors.
5. **Time types.** `datetime2(6)`; `datetime2(7)` is not used in keys or clustered indexes (mirroring constraint).
6. **Reserved words.** Columns named `open`, `close`, `value` are bracket-quoted in SQL.
7. **Tables updated in place.** `market.fred_daily` is updated when a value is revised, and its key has no `IGNORE_DUP_KEY`.

## Schemas

| Schema | Purpose | Tables |
| --- | --- | --- |
| `market` | Raw and near-raw market data, reference series, positioning | `ct_depth`, `ct_spot`, `ct_tick`, `ct_backfill_log`, `bn_*`, `fred_daily`, `us_treasury_10y`, `vix_index`, `cftc_disagg_weekly`, `cftc_tff_weekly` |
| `bars` | Summarised data | `ctrader_ohlcv`, `ctrader_ohlcv_progress`, `metrics_1m` to `metrics_1h`, `vap_run`, `vap_level`, `symbol_manual` |
| `trading` | The trading warehouse | `at_*` |
| `archive` | Historical copies from outside sources | `binance_*` (data.binance.vision), `kusto_agg_dom_*` |
| `meta` | Loader bookkeeping | `load_log`, `datasets`, `ship_offset` |

## QuestDB design rules

- Every table (23 at generation time) has a designated timestamp `ts`, hourly partitions and a 47-hour TTL, including the trading `at_*` tables. The durable copy of everything is in Fabric.
- Low-cardinality text columns (`account`, `symbol`, `broker`, `side`) are `SYMBOL` columns.
- `at_*` rows are labelled with `instance`, `timeframe` and `run_mode`.
- Rows are deduplicated on write; QuestDB is not a system of record. Anything older than the retention is only in Fabric.

## Load paths

| Data | Path | Code |
| --- | --- | --- |
| cTrader depth, spot (live) | collector, then NATS, then writer to QuestDB; shipper from NATS to Fabric `market.ct_*` | `rust/ct-collector`, `dataplane`, fabric-shipper |
| Binance market data (live) | collector, then NATS, then writer to QuestDB; shipper to Fabric `market.bn_*` | `rust/bn-collector`, `dataplane` |
| cTrader historical ticks | read-only backfill from the Open API | `tools/ctrader_backfill` to `market.ct_tick`, `market.ct_backfill_log` (Fabric only: the QuestDB copy was dropped in P9, `dataplane/p9.py:59`) |
| cTrader trendbars (bars) | read-only collector, closed bars only | `tools/ctrader_bars` to `bars.ctrader_ohlcv`, `bars.ctrader_ohlcv_progress` |
| Metrics bars | flat export from QuestDB depth | `webapp/export_flat.py` to SQLite `metrics_*` and Fabric `bars.metrics_*` |
| Trading warehouse | journals synced every 5 minutes | `tools/trade_warehouse` to QuestDB `at_*` and Fabric `trading.at_*` |
| FRED series | public CSV, diff sync | `tools/macro_daily` (`us_treasury_10y`, `vix_index`), `tools/research_data` (`fred_daily`) |
| CFTC positioning | yearly files, bulk insert | `tools/research_data` to `market.cftc_*` |
| Archives | one-off loads | `tools/fabric_sink` to `archive.*` |
| Loader bookkeeping | written by the loaders | `meta.load_log`, `meta.ship_offset` |

## Size and growth (approximate, 2026-12-14)

Largest tables by rows: `market.bn_book_ticker` (3.4 billion), `market.ct_tick` (211 million), `market.bn_agg_trade` (153 million),
`archive.binance_aggtrades` (109 million), `market.bn_book_l5` (72 million), `market.bn_depth_update` (55 million),
`bars.ctrader_ohlcv` (33 million), `market.ct_depth` (31 million), `market.ct_spot` (20 million). QuestDB is about 35 GB on disk.
Counts are in PHYSICAL_CATALOG.md.

## Provenance of the newer tables

| Table | Created by | Branch of origin (merge status at 2026-12-14) |
| --- | --- | --- |
| `bars.ctrader_ohlcv`, `bars.ctrader_ohlcv_progress` | `tools/ctrader_bars/fabric_store.py` | `feat/ctrader-xauusd-bars` (not merged) |
| `market.us_treasury_10y`, `market.vix_index` | `tools/macro_daily/store.py` | `feat/ctrader-xauusd-bars` (not merged) |
| `market.fred_daily`, `market.cftc_disagg_weekly`, `market.cftc_tff_weekly` | `tools/research_data/store.py` | `feat/research-data` (not merged) |

## Regenerating the catalog

```bash
venv/bin/python -m tools.datamodel.gen_physical
```
