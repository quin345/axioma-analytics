# Logical model

Entities, identifiers, attributes, grain, relationships and rules, independent of the storage engine. Entity names are those of
[CONCEPTUAL.md](CONCEPTUAL.md). Full column lists are in [PHYSICAL_CATALOG.md](PHYSICAL_CATALOG.md); only identifying and
defining attributes are listed here.

## Conventions

| Topic | Rule |
| --- | --- |
| Time | UTC everywhere. `ts` is the event time (exchange or broker). `ts_recv` is the time our collector received it. Bars use the open time (`ts` in `bars.ctrader_ohlcv`) or the slot end (`slot_end` in `bars.metrics_*`). Trading tables carry both `ts` and epoch-millisecond `*_ms` columns |
| Instrument identity | cTrader streams are identified by the triple (broker, account, symbol id). The same symbol on two accounts is two instruments. Binance instruments are identified by the symbol text (venue-level) |
| Instrument names | The broker symbol name (`XAUUSD.pro`) is not the store symbol (`XAUUSD`). `bars.ctrader_ohlcv.symbol` is the store symbol; `bars.metrics_*.symbol_name` is the broker name |
| Prices | Prices are stored as decimal values. cTrader wire prices are integers of price x 1e5, converted at ingest (the symbol's digits are not the scale) |
| Idempotency | Every event and bar table has a natural key. Loads are repeatable: a duplicate row is dropped, never added |
| Closed bars only | A bar is stored only when its period has closed (`bars.ctrader_ohlcv`), so bars are append-only |
| Point in time | Reference series and positioning reports are used from the day after their date or release; the stored date is the observation date |
| Relationships | No foreign keys are declared in Fabric (checked in `sys.foreign_keys`: 0, and 0 check constraints). Every relationship below is a convention enforced by the loaders |

## Markets

### Venue, Account, Instrument

- **Venue**: broker or exchange. Values in use: `icmarketssc`, `acgmarkets` (cTrader), `binance` (USD-M futures).
- **Account**: identifier is (venue, account id). cTrader accounts are numeric (`ctidTraderAccountId`); collection accounts and the
  demo execution account are different rows.
- **Instrument**: identifier is (venue, account, symbol id) for cTrader and (venue, symbol) for Binance. Attributes: broker
  symbol name, standardised name, asset class.
- Physical: there is no venue, account or instrument table in Fabric. Instrument attributes are repeated inside the bar and
  market tables, in `bars.symbol_manual` (4 rows of manual names), in the streams overlay file
  (`deploy/ctrader_streams.toml`, `/etc/axioma/ctrader_streams.local.toml`), in the SQLite `symbol_mapping` table, and in the
  embeddings store's own `symbols` table.

### Quote event

- Identifier: cTrader spot (account, symbol id, `ts`, `seq`); cTrader depth top (see Depth event); Binance book ticker (`ts`, symbol, `update_id`); cTrader historical tick (`ts`, broker, symbol id, side, price).
- Attributes: bid, ask, receive time (live streams), side (historical tick).
- Physical: `market.ct_spot`, `market.ct_tick`, `market.bn_book_ticker`; QuestDB `ct_spot`, `bn_book_ticker`.

### Depth event

- Identifier: cTrader depth event (account, symbol id, `ts`, `event_seq`); Binance depth update (`ts`, symbol, `final_update_id`, side, price); Binance depth snapshot (`ts`, symbol, `snapshot_id`, side, level); Binance order-book level tables keyed by `final_update_id` (`market.bn_book_l5` and `market.bn_book_l2`).
- Attributes: sizes and prices per side, derived imbalance and spread (cTrader), levels (Binance).
- Physical: `market.ct_depth`, `market.bn_depth_update`, `market.bn_depth_snapshot`, `market.bn_book_l5`, `market.bn_book_l2`; QuestDB `ct_depth`, `bn_book_l5`, `bn_book_l20`, `bn_depth_snapshot`; archive `archive.binance_bookdepth` (percent-depth) and `archive.kusto_agg_dom_*` (retired Kusto copies).

### Trade print

- Identifier: Binance aggregate trade (`ts`, symbol, `agg_id`).
- Physical: `market.bn_agg_trade`, `archive.binance_aggtrades`; QuestDB `bn_agg_trade`.

### Mark and funding

- Identifier: (`ts`, symbol).
- Physical: `market.bn_mark_price`, `archive.binance_funding`; QuestDB `bn_mark_price`; later additions `bn_force_order`, `bn_trading_session` (QuestDB).

## Bars and metrics

### Bar

- Identifier: (broker, account, symbol, period, open time) for cTrader trendbars; (symbol, kind, open time) for Binance klines.
- Attributes: open, high, low, close, volume.
- Grain: one row per instrument, per period (M1, M2, M3, M4, M5, M10, M15, M30, H1, H4, H12, D1, W1, MN1), per period start.
- Rule: stored only when closed. A progress record per (broker, account, symbol, period) states whether the backfill reached the broker's first bar.
- Physical: `bars.ctrader_ohlcv`, `bars.ctrader_ohlcv_progress`, `archive.binance_klines`.

### Metrics bar

- Identifier: (account, symbol id, slot end) at 1, 5, 15, 30 and 60 minutes.
- Attributes: mid open, high, low, close, return, spread statistics, realised volatility, autocorrelation, order-flow and book imbalance, burst counts, tick-timing statistics, volume-at-price points of control and value-area bounds.
- Physical: `bars.metrics_1m`, `_5m`, `_15m`, `_30m`, `_1h`; SQLite `metrics_*` in `webapp/data/axioma.db`; Binance equivalents `archive.binance_metrics`, `archive.binance_minute_flow`.

### Volume profile

- Identifier: a profile run (id) and its price levels (run id, price).
- Attributes: window, as-of time, point of control, value-area bounds, total volume, high-volume nodes; per level volume and tick count.
- Physical: `bars.vap_run`, `bars.vap_level`; SQLite `vap_run`, `vap_level`.

## Reference and positioning

### Reference series

- Identifier: (series id, observation date).
- Attributes: value, source, fetch time.
- Series held: FRED `DGS10` (10-year yield), `VIXCLS` (VIX close), `DFII10`, `T10YIE`, `DGS2`, `DFF`, `DTWEXBGS`, `GVZCLS`.
- Rule: revised values update in place; the series is complete from the first observation the source publishes.
- Physical: `market.fred_daily` (generic), `market.us_treasury_10y` and `market.vix_index` (two earlier single-series tables).

### Positioning report

- Identifier: (contract code, report date). Weekly.
- Attributes: open interest and long, short and spread positions by trader group. Commodity contracts report managed money, producers/merchants and swap dealers; financial contracts report leveraged funds, asset managers and dealers.
- Rule: the report date is the Tuesday of the position, published the following Friday; use it point in time.
- Physical: `market.cftc_disagg_weekly` (gold, silver, WTI), `market.cftc_tff_weekly` (ten-year note, euro, yen, dollar index).

## Trading

The trading chain is keyed by the bot instance and the run within it. `instance` names the bot (for example a symbol and timeframe),
and `run_id` is unique within an instance.

| Entity | Identifier | Key links | Physical |
| --- | --- | --- | --- |
| Trading instance | `instance` (text label) | carried on every trading row; also labels `timeframe` and `run_mode` | column only |
| Run | (instance, `run_id`) | account, git revision, configuration | `trading.at_run` |
| Signal | (instance, `signal_id`) | run id, instrument (symbol id), decision and reason | `trading.at_signal` |
| Order | (instance, `client_order_id`) | run id, signal id, broker order id | `trading.at_order` |
| Fill | (instance, `id`) | client order id, broker order id, position id, deal id | `trading.at_fill` |
| Trade | (instance, `id`) | run id, signal id, entry and exit client order ids, position id | `trading.at_trade` |
| Risk event | (instance, `id`) | run id, optional client order id | `trading.at_risk_event` |
| State transition | (instance, `id`) | run id, client order id | `trading.at_transition` |
| Decision bar | (`ts`, instance, symbol id) | the bar the bot decided on | `trading.at_bar` |
| Journal schema version | (instance, version) | schema versions applied to a journal | `trading.at_schema_version` |

QuestDB holds the same `at_*` tables for the recent window. A Strategy is a file in `research/strategy_catalog/<name>/strategy.toml`
(with a card and verdict), not a table; a Trading instance references it through its configuration.

## Research and content

- **News document**: identifier (document id), unique per (source, source item id). Attributes: url, title, body, publish time
  (UTC, millisecond precision) and the raw timestamp as received, ingest time. Linked to symbols many-to-many with a provider
  relevance score. One **Embedding** per (document, model name, model version): dimension and the float32 vector.
- Physical: the embeddings store, separate from `webapp/data/axioma.db` by design. Schema `research/embeddings/schema.sql`
  (`symbols`, `documents`, `document_symbols`, `embeddings`). This is the only store that declares foreign keys.

## Operations

| Entity | Identifier | Physical |
| --- | --- | --- |
| Data load | `load_id` | `meta.load_log` |
| Dataset inventory | target table | `meta.datasets` (older; does not list the newer tables) |
| Stream offset | (stream, consumer) | `meta.ship_offset` |
| Collector event | event time, symbol, kind | `market.bn_collector_event` (heap), QuestDB `bn_collector_event`, `dp_writer_event` |
| Data gap | gap time | QuestDB `dp_gap`, `dp_visibility` |
| Backfill log | broker, symbol id, side, day | `market.ct_backfill_log` (heap) |

## Logical relationship diagram

```mermaid
erDiagram
    INSTRUMENT ||--o{ BAR : "broker,account,symbol"
    INSTRUMENT ||--o{ QUOTE_EVENT : "account,symbol_id"
    INSTRUMENT ||--o{ DEPTH_EVENT : "account,symbol_id"
    INSTRUMENT ||--o{ METRICS_BAR : "account,symbol_id"
    RUN ||--o{ SIGNAL : "instance,run_id"
    SIGNAL ||--o{ ORDER : "instance,signal_id"
    ORDER ||--o{ FILL : "instance,client_order_id"
    ORDER ||--o{ STATE_TRANSITION : "instance,client_order_id"
    RUN ||--o{ TRADE : "instance,run_id"
    RUN ||--o{ RISK_EVENT : "instance,run_id"
    SIGNAL ||--o| TRADE : "instance,signal_id"
    VOLUME_PROFILE ||--o{ VOLUME_LEVEL : "run_id"
    NEWS_DOCUMENT ||--o{ EMBEDDING : "document_id"
```

## Observed issues (recorded, not fixed)

These are properties of the current physical design that the logical model has to live with.

1. **No instrument dimension.** Instrument identity is a triple repeated in every table, with no table that defines it. Joins
   between tables depend on matching text and numbers by convention.
2. **Identifier types differ between tables.**

   | Column | Type and table |
   | --- | --- |
   | account | `bigint` in `bars.ctrader_ohlcv`; `varchar(32)` in `market.ct_*`; `varchar(256)` as `ctid_trader_account` in `bars.metrics_*` and `bars.symbol_manual` |
   | symbol id | `bigint` in `bars.metrics_*` and `trading.at_*`; `varchar(32)` in `market.ct_*`; `varchar(256)` in `bars.vap_run` |
   | symbol | store symbol `XAUUSD` in `bars.ctrader_ohlcv`; broker name `XAUUSD.pro` in `bars.metrics_*` (`symbol_name`) |
3. **Time as text in keys.** `slot_end` is `varchar(256)` in the primary key of `bars.metrics_*`.
4. **No declared referential integrity in Fabric.** Zero foreign keys and zero check constraints. Only the embeddings store declares foreign keys.
5. **Tables without a primary key.** `market.bn_collector_event`, `market.ct_backfill_log`, `bars.vap_level` (heaps).
6. **Two shapes for reference series.** `market.us_treasury_10y` and `market.vix_index` duplicate what `market.fred_daily` stores
   generically for other series.
7. **Stale inventory.** `meta.datasets` does not include the 2026-11 and later tables.
