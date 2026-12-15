# Physical model: tick analytics

Exact tables per store for the entities of [03-LOGICAL.md](03-LOGICAL.md). Columns, types and approximate row counts are copied
from [../PHYSICAL_CATALOG.md](../PHYSICAL_CATALOG.md) (generated 2026-12-14); QuestDB DDL is checked against
`dataplane/rows/questdb.py`. Design reasons are in `docs/DATA_PLATFORM.md` and [../PHYSICAL.md](../PHYSICAL.md).

## Stores

| Store | Role for this slice | Retention |
| --- | --- | --- |
| NATS JetStream `MD_CTRADER` | Transport and 72-hour replay buffer; subjects `md.ctrader.>`, 10 GB cap, file storage, S2 compression (`dataplane/streams.py`) | 72 h or 10 GB |
| QuestDB (local) | Hot store read by the webapp and the export cron | 47 h TTL, hourly partitions |
| Fabric SQL `axioma-research` | Permanent store; history for the webapp, research, backfill | permanent |
| SQLite `webapp/data/axioma.db` | Per-slot metrics, volume profiles, instrument catalogue | permanent, local |

## QuestDB

Both tables: designated timestamp `ts`, `PARTITION BY HOUR`, `TTL 47 HOURS`, WAL, `DEDUP UPSERT KEYS` (DDL in `dataplane/rows/questdb.py`).
Created by the writer (`dataplane-ct-writer`, `CREATE TABLE IF NOT EXISTS`). Row counts: not in the catalog (QuestDB is not counted); about 16,000 rows per hour on 2026-11-23 (see [05](05-DATA-FLOW.md)).

### `ct_depth` (dedup keys `ts, account, symbol_id, event_seq`)

| column | type | note |
| --- | --- | --- |
| ts | TIMESTAMP | exchange time |
| ts_recv | TIMESTAMP | collector receive time |
| account, symbol_id, broker | SYMBOL (capacity 256) | |
| event_seq | LONG | |
| total_bid, total_ask, best_bid, best_ask | DOUBLE | prices scaled by 100000 |
| imbalance, imbalance_ratio, vwap_bid, vwap_ask, vwap_spread, rel_spread, rel_vwap_spread | DOUBLE | |
| valid | BOOLEAN | |
| bids, asks | VARCHAR | JSON text, `[[price, size], ...]` |

### `ct_spot` (dedup keys `ts, account, symbol_id, seq`)

| column | type |
| --- | --- |
| ts, ts_recv | TIMESTAMP |
| account, symbol_id, broker | SYMBOL |
| seq | LONG |
| bid, ask | DOUBLE |

`ct_tick` and `ct_backfill_log` no longer exist in QuestDB: `dataplane/p9.py:59` lists them in `FABRIC_ONLY` (dropped in P9).

## Fabric

Rowstore, clustered primary key, `IGNORE_DUP_KEY = ON`, `DATA_COMPRESSION = PAGE` unless stated. A repeat of a key is silently dropped.

| Table | Rows (approx.) | Primary key | Columns |
| --- | --- | --- | --- |
| `market.ct_depth` | 30,971,176 | (`account`, `symbol_id`, `ts`, `event_seq`) | the QuestDB columns; `ts`, `ts_recv` `datetime2(6)`; `account`, `symbol_id`, `broker` `varchar(32)`; `event_seq` `bigint`; numerics `float`; `valid` `bit`; `bids`, `asks` `varchar(max)` |
| `market.ct_spot` | 20,309,823 | (`account`, `symbol_id`, `ts`, `seq`) | `ts`, `ts_recv` `datetime2(6)`; `account`, `symbol_id`, `broker` `varchar(32)`; `seq` `bigint`; `bid`, `ask` `float` |
| `market.ct_tick` | 210,769,742 | (`ts`, `broker`, `symbol_id`, `side`, `price`) | `ts` `datetime2(6)`; `broker`, `symbol_id`, `side` `varchar(32)` not null; `account`, `symbol` `varchar(32)`; `price` `float` |
| `market.ct_backfill_log` | 1,510 | none (heap) | `ts` `datetime2(6)`; `broker`, `symbol_id`, `side`, `status` `varchar(32)`; `day` `datetime2(6)`; `rows` `bigint`; `detail` `varchar(256)` |
| `archive.kusto_agg_dom_acgmarkets_136` | 2,608,046 | (`ts`, `ingest_ts`, `seq`) | `ts`, `ingest_ts` `datetime2(6)`; `seq` `bigint`; `bid`, `ask` `float` |
| `archive.kusto_agg_dom_icmarketssc_41` | 0 | (`ts`, `ingest_ts`, `seq`) | same |
| `bars.metrics_1m` | 177,816 | (`ctid_trader_account`, `symbol_id`, `slot_end`) | 59 columns, see below |
| `bars.metrics_5m` | 37,841 | same | 66 columns |
| `bars.metrics_15m` | 15,842 | same | 66 columns |
| `bars.metrics_30m` | 7,998 | same | 66 columns |
| `bars.metrics_1h` | 4,070 | same | 66 columns |
| `bars.vap_run` | 68 | (`id`) | `id` `bigint`; `symbol_id`, `as_of`, `computed_at` `varchar(256)`; `window_minutes` `bigint`; `poc`, `va_low`, `va_high`, `total_volume` `float`; `high_volume_nodes` `varchar(1024)` |
| `bars.vap_level` | 1,200 | none (heap, no compression) | `run_id` `bigint`; `price`, `volume` `float`; `ticks` `bigint` |
| `bars.symbol_manual` | 4 | (`broker`, `ctid_trader_account`, `symbol_id`) | `symbol_id` `bigint`; names, `updated_at` `varchar(256)` |

Notes

- The Fabric `ct_depth` key includes `ts` as the QuestDB dedup key does: before the 2026-11-20 collector fix `eventSeq` was reused after restarts, so `(account, symbol_id, event_seq)` alone would drop real events (`dataplane/rows/arrow.py`).
- The Kusto archive tables hold the history copied from the retired `agg_dom`; `market.ct_depth` also contains it (`webapp/depth_source.py` reads `market.ct_depth` only).
- `bars.metrics_*` identity columns: `slot_start`, `slot_end`, `broker`, `ctid_trader_account` (all `varchar(256)`; `slot_end` and the account are the not-null key parts), `symbol_id` `bigint`, `symbol_name`, `standardized_name`, `asset_class`. Then `has_data`, `events`, `book_buckets` (`bigint`), the mid, spread, volatility, autocorrelation, flow, burst and tick-timing measures (`float`, counts `bigint`), seven `vap_<w>m_*` columns per lookback (`poc`, `va_low`, `va_high`, `volume_events`, `hvn_count`, `hvn_top_price`, `coverage`) and `computed_at`. The 1-minute table has lookbacks 15, 30, 60; the others 60, 120, 180, 240.
- The Fabric metric tables are rowstore with `IGNORE_DUP_KEY`, which cannot replace a row, so `webapp/bars_sink.py` upserts by deleting the slot range then inserting, in one transaction per instrument.
- Partitioning: Fabric tables are not partitioned (not verified beyond the catalog, which lists no partition scheme).

## SQLite `webapp/data/axioma.db`

| Table | Rows | Primary key | Notes |
| --- | --- | --- | --- |
| `metrics_1m` | 177,858 | (`ctid_trader_account`, `symbol_id`, `slot_end`) | same columns as Fabric; `symbol_id` `INTEGER`, times `TEXT`; index on `slot_end` |
| `metrics_5m` | 37,847 | same | |
| `metrics_15m` | 15,842 | same | |
| `metrics_30m` | 7,998 | same | |
| `metrics_1h` | 4,070 | same | |
| `vap_run` | 108 | `id` (autoincrement); unique (`symbol_id`, `window_minutes`, `as_of`) | `symbol_id` holds `account:symbol` text; index `idx_vap_run_lookup` |
| `vap_level` | 240 | none; `run_id` references `vap_run(id)` with delete cascade | index `idx_vap_level_run`; only the detail window is kept (`prune_levels`) |
| `symbol_mapping` | 0 | (`broker`, `ctid_trader_account`, `symbol_id`) | wholesale snapshot of the Fabric `ctrader_metadata` database; empty at generation |
| `symbol_manual` | 7 | same | hand-maintained overlay loaded from `webapp/symbols_manual.csv`; wins over `symbol_mapping` |

SQLite is written with upserts (`INSERT OR REPLACE` semantics on the primary key). `vap_run` is the durable record; only `vap_level` is trimmed (`webapp/app.py`, `_compute_vap`).

## Logical to physical mapping

| Logical entity | QuestDB | Fabric | SQLite |
| --- | --- | --- | --- |
| Broker and Account | columns `broker`, `account` | columns in every table above | `symbol_mapping`, `symbol_manual` |
| Instrument | none | `bars.symbol_manual`; columns in event tables | `symbol_mapping`, `symbol_manual` |
| Quote event | `ct_depth` | `market.ct_depth`; history in `archive.kusto_agg_dom_*` | none |
| Spot quote | `ct_spot` | `market.ct_spot` | none |
| Historical tick | none (dropped in P9) | `market.ct_tick` | none |
| Backfill run | none (dropped in P9) | `market.ct_backfill_log` | none |
| Analytics slot metric | none | `bars.metrics_1m`, `_5m`, `_15m`, `_30m`, `_1h` | `metrics_1m` ... `metrics_1h` |
| Volume-at-price profile | none | `bars.vap_run`, `bars.vap_level` | `vap_run`, `vap_level` |

## Observed issues (physical level)

- Types of the same identifier differ: account is `SYMBOL` (QuestDB), `varchar(32)` in `market.ct_*`, `varchar(256)` as `ctid_trader_account` in `bars.metrics_*`; symbol id is `SYMBOL`, `varchar(32)`, `bigint` (`bars.metrics_*`) and `varchar(256)` (`bars.vap_run`).
- `slot_end` is text in the metrics primary key (inherited from SQLite), so ordering and range scans compare strings.
- `bars.vap_level` and `market.ct_backfill_log` are heaps without a key; a re-run of the backfill appends log rows.
- Row counts of the Fabric and SQLite metric tables differ slightly (for example `metrics_1m` 177,816 against 177,858) because they were read at different moments.
