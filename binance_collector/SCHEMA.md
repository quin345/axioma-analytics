# QuestDB schema (contract)

All tables: `TIMESTAMP(ts) PARTITION BY HOUR TTL 23 HOURS WAL` (since P9, decision D8: QuestDB keeps at most 24 h; history is in Fabric `market.*`), created idempotently at startup
(`schema.py`). Timestamps are TIMESTAMP (microseconds, UTC). Three clocks everywhere:
`ts` = exchange transaction time `T` (for bn_mark_price: event time `E`), `event_ts` =
event time `E`, `recv_ts` = local `time.time_ns()` at message receipt, before JSON parse.
Replays after reconnects are absorbed by `DEDUP UPSERT KEYS`.

| table | columns | dedup keys |
|---|---|---|
| bn_book_ticker | ts, event_ts, recv_ts, symbol, update_id LONG, bid_px, bid_qty, ask_px, ask_qty | ts, symbol, update_id |
| bn_agg_trade | ts, event_ts, recv_ts, symbol, agg_id LONG, price, qty, first_trade_id LONG, last_trade_id LONG, is_buyer_maker BOOLEAN | ts, symbol, agg_id |
| bn_depth_snapshot | ts, recv_ts, symbol, snapshot_id LONG, side, level INT (1 = best), price, qty | ts, symbol, snapshot_id, side, level |
| bn_book_l5 | ts, event_ts, recv_ts, symbol, final_update_id, bid_px_1..5, bid_qty_1..5, ask_px_1..5, ask_qty_1..5, bid_qty_sum_5, ask_qty_sum_5, mid, microprice | ts, symbol, final_update_id |
| bn_mark_price | ts, recv_ts, symbol, mark_px, index_px, est_settle_px, funding_rate, next_funding_ts TIMESTAMP | ts, symbol |
| bn_collector_event | ts (local time), symbol, kind SYMBOL, detail STRING | none |

Semantics
- Market-data shape (all symbols, XAUUSDT included): top 5 order-book levels (`bn_book_l5`) plus trades
  (`bn_agg_trade`), `bn_book_ticker` and `bn_mark_price`. The collector still consumes the
  `@depth@100ms` diff stream and keeps the full local book to stay in sync, but diffs are not stored:
  `bn_depth_update` and `bn_book_l2` are no longer written (existing tables age out; see CHANGELOG 2026-11-21).
- bn_depth_snapshot: top 5 levels per side of the REST snapshot (1000 levels are fetched and used in
  memory for sync) at every (re)sync and every drift check.
- bn_book_l5: a row only when any of the top-5 prices/quantities differs from the last emitted row of
  that symbol; the first row after every (re)sync is always emitted. Levels missing from a thin book are
  NULL. `mid = (bid_px_1 + ask_px_1)/2`; `microprice = (ask_px_1*bid_qty_1 + bid_px_1*ask_qty_1) / (bid_qty_1 + ask_qty_1)`.
  `*_qty_sum_5` sum the top BOOK_LEVELS (default and maximum 5) levels. Created `PARTITION BY HOUR TTL 23 HOURS`.
- bn_collector_event.kind: start, connect, disconnect, snapshot, resync, drift, stall, error.
