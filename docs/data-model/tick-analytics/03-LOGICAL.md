# Logical model: tick analytics

Entities of [02-CONCEPTUAL.md](02-CONCEPTUAL.md) with identifier, attributes, grain, cardinality and rules, independent of the
engine. Conventions (UTC, price scale, idempotency, no declared foreign keys) are those of [../LOGICAL.md](../LOGICAL.md). The
physical tables are in [04-PHYSICAL.md](04-PHYSICAL.md).

## Entities

### Broker and Account

- Identifier: Broker = broker name (`icmarketssc`, `acgmarkets`); Account = (broker, account id), `ctidTraderAccountId`.
- Grain: one per broker, one per account. Neither has its own table; both are columns of the event tables.
- Rule: the webapp lists only `icmarketssc` (`CTRADER_BROKER`, `webapp/app.py`), after mapping spelling variants with `BROKER_ALIASES` (`icmarkets` becomes `icmarketssc`).

### Instrument

- Identifier: (broker, account, symbol id). A symbol id alone is not unique across brokers (`webapp/app.py`, `_triple`).
- Attributes: broker symbol name (`XAUUSD.pro`), standardised name, asset class.
- Grain: one per account and symbol id. No instrument table in Fabric or QuestDB; the catalogue is the SQLite `symbol_mapping` snapshot overlaid by `symbol_manual` (manual wins per triple).
- Rule: an instrument collected but absent from the catalogue is still listed, with null names.

### Quote event

- Identifier: (account, symbol id, `ts`, `event_seq`).
- Attributes: `ts` (exchange time: the latest spot timestamp of the symbol), `ts_recv` (collector receive time), broker, `total_bid`, `total_ask`, `best_bid`, `best_ask`, `imbalance`, `imbalance_ratio`, `vwap_bid`, `vwap_ask`, `vwap_spread`, `rel_spread`, `rel_vwap_spread`, `valid`, `bids`, `asks` (JSON arrays of `[price, size]`, best first).
- Grain: one row per depth event per instrument. `event_seq` starts at wall-clock microseconds when the collector starts and rises by one per event, so it stays unique across restarts.
- Cardinality: an instrument has many quote events; a bucket, slot or profile groups many.
- Derivations (`ctrader_collector/collector/aggregate.py`): `imbalance = total_bid - total_ask`; `imbalance_ratio = imbalance / (total_bid + total_ask)` or null when the sum is 0; `rel_spread = (best_ask - best_bid) / mid`; `mid = (best_bid + best_ask) / 2`.
- Prices are stored scaled by 100000 (`cfg.price_scale`) and divided at read.

### Spot quote

- Identifier: (account, symbol id, `ts`, `seq`).
- Attributes: broker, `ts_recv`, `bid`, `ask` (each null when unchanged in that event).
- Grain: one row per spot event. `seq` is a collector-local counter per stream.

### Historical tick

- Identifier: (`ts`, broker, symbol id, side, price). Account is not in the key, so ticks of the same quote seen through two accounts of one broker collapse into one row.
- Attributes: account, store symbol (`XAUUSD`), side (`bid` or `ask`), price.
- Grain: one row per price change of one side. Millisecond time.

### Backfill run

- Identifier: broker, symbol id, side, day (no key declared; a heap table).
- Attributes: write time, row count, status (`ok`, `empty`, `partial`), detail (inserted and duplicate counts).
- Grain: one row per side per UTC day per run; a re-run adds another row.

### Analytics slot metric

- Identifier: (account, symbol id, `slot_end`) for each slot width 1, 5, 15, 30 and 60 minutes.
- Attributes: identity (broker, names, asset class), `has_data`, `events`, `book_buckets`, mid open/high/low/close, log return, change percent, spread mean/median/min/max, relative spread mean, realised volatility percent, autocorrelation lags 1 to 3 and its band, flow buy and sell events, flow imbalance, book imbalance, burst threshold, count and 60 s impact, tick timing (distinct timestamps, shared-timestamp share, median gap ms), and the volume-at-price summary per lookback (point of control, value-area bounds, event volume, high-volume-node count and top price, coverage).
- Grain: one row per instrument per closed slot. Lookbacks are 60, 120, 180 and 240 minutes for the 5, 15, 30 and 60 minute slots, and 15, 30 and 60 minutes for the 1 minute slot (`TIMEFRAMES`, `webapp/export_flat.py`).
- Rule: a slot is `[slot_start, slot_end)` and is keyed on `slot_end`, so a row uses only data available at its end. Re-exporting a slot replaces its row.

### Volume-at-price profile

- Identifier: run id (`vap_run`) with unique (instrument key, window minutes, as-of); levels keyed by (run id, price).
- Attributes (run): window minutes, as-of (floored to the 5-minute grid), computed at, point of control, value-area low and high, total volume, high-volume nodes. Attributes (level): price, volume, ticks.
- Grain: one run per instrument, window and 5-minute stop; many levels per run (at most 60 bins).
- Cardinality: one run has many levels. The run's instrument key is the text `account:symbol_id` (`db.instrument_key`, `webapp/db.py`), or the bare symbol id when the account is unknown.

## Business rules

| Rule | Statement | Where |
| --- | --- | --- |
| Dedup key, depth | (`ts`, account, symbol id, `event_seq`); a repeat is dropped, not added | QuestDB `DEDUP UPSERT KEYS`; Fabric `PRIMARY KEY ... IGNORE_DUP_KEY` |
| Dedup key, spot | (`ts`, account, symbol id, `seq`) | same |
| Dedup key, tick | (`ts`, broker, symbol id, side, price) | Fabric `market.ct_tick` |
| Valid flag | `valid` is carried on every quote event. The collector sets it `True` at book creation and never changes it; no reader filters on it (see [06](06-QUALITY-AND-ISSUES.md)) | `order_book.py`, `aggregate.py` |
| Missing side | A bucket with no best bid or no best ask is skipped by every analytic (`_valid_mids`) | `analytics.py` |
| Bucket | `floor(ts, 10 s)`; the book of the bucket is the row with the greatest (`ts`, `event_seq`); `imbalance_ratio` is the mean of non-null values; `events` is the row count | `depth_source.bucket_series` |
| Imbalance, book | Mean `imbalance_ratio` of a window. Reported for reference; it sits near 0 because the ladder's slot sizes are fixed | `analytics.order_flow` |
| Imbalance, flow (proxy) | Each bucket is signed by the tick rule on the mid (up +1, down -1, unchanged inherits the last non-zero). `imbalance = (buy - sell) / (buy + sell)` over event counts, in [-1, 1] | `analytics.order_flow` |
| Burst | A bucket whose event count is at or above the 95th percentile of the window and whose mid moved; direction is the sign of the move. Impact at horizon h is `sign * (mid[i+h] - mid[i-1]) / mid[i-1]` in basis points, h in 1, 3, 6, 18, 30 buckets (10 s to 5 min) | `analytics.burst_impact` |
| Tick gap | Gaps are between distinct millisecond timestamps; shared-timestamp share is `(events - distinct) / events`; bins start at 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000 ms | `analytics.tick_gaps` |
| Volatility | Standard deviation of log returns of the 10 s mids, annualised by `sqrt(365*24*3600 / 10)`, in percent | `analytics.rolling_volatility` |
| Slots | 1, 5, 15, 30, 60 minutes; export re-reads the last 3 slots (5 for 1 minute) so a missed run heals | `export_flat.py`, `deploy/axioma-flat.cron` |
| Horizon | QuestDB serves a window only if it lies within 47 hours; older windows and streams QuestDB lacks come from Fabric | `depth_source.QUESTDB_HORIZON_HOURS` |

## Logical entity diagram

```mermaid
erDiagram
    INSTRUMENT ||--o{ QUOTE_EVENT : produces
    INSTRUMENT ||--o{ SPOT_QUOTE : produces
    INSTRUMENT ||--o{ HISTORICAL_TICK : has
    INSTRUMENT ||--o{ ANALYTICS_SLOT_METRIC : summarised_in
    INSTRUMENT ||--o{ VOLUME_PROFILE_RUN : profiled_in
    VOLUME_PROFILE_RUN ||--o{ VOLUME_PROFILE_LEVEL : has
    BACKFILL_RUN ||--o{ HISTORICAL_TICK : fetched

    INSTRUMENT {
        string broker PK
        string account PK
        string symbol_id PK
        string symbol_name
        string standardized_name
        string asset_class
    }
    QUOTE_EVENT {
        string account PK
        string symbol_id PK
        timestamp ts PK
        long event_seq PK
        timestamp ts_recv
        string broker
        double best_bid
        double best_ask
        double total_bid
        double total_ask
        double imbalance
        double imbalance_ratio
        double rel_spread
        boolean valid
        json bids
        json asks
    }
    SPOT_QUOTE {
        string account PK
        string symbol_id PK
        timestamp ts PK
        long seq PK
        double bid
        double ask
    }
    HISTORICAL_TICK {
        timestamp ts PK
        string broker PK
        string symbol_id PK
        string side PK
        double price PK
    }
    BACKFILL_RUN {
        string broker
        string symbol_id
        string side
        date day
        long rows
        string status
    }
    ANALYTICS_SLOT_METRIC {
        string account PK
        long symbol_id PK
        string slot_end PK
        long events
        double realised_vol_pct
        double flow_imbalance
        long burst_count
    }
    VOLUME_PROFILE_RUN {
        long id PK
        string symbol_id
        long window_minutes
        string as_of
        double poc
        double va_low
        double va_high
    }
    VOLUME_PROFILE_LEVEL {
        long run_id
        double price
        double volume
        long ticks
    }
```

## Observed issues (logical level)

- The instrument has no table; its triple is repeated in every table with different types (see [04-PHYSICAL.md](04-PHYSICAL.md) and [../LOGICAL.md](../LOGICAL.md)).
- A historical tick cannot be tied to the account that fetched it, because the key omits the account.
- `valid` carries no information today (see [06](06-QUALITY-AND-ISSUES.md)).
