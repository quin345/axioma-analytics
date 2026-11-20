# QuestDB schema (contract)

All tables: `TIMESTAMP(ts) PARTITION BY DAY WAL`, created idempotently at startup
(`schema.py`). Timestamps are TIMESTAMP (microseconds, UTC). Three clocks everywhere:
`ts` = exchange transaction time `T` (for bn_mark_price: event time `E`), `event_ts` =
event time `E`, `recv_ts` = local `time.time_ns()` at message receipt, before JSON parse.
Replays after reconnects are absorbed by `DEDUP UPSERT KEYS`.

| table | columns | dedup keys |
|---|---|---|
| bn_book_ticker | ts, event_ts, recv_ts, symbol, update_id LONG, bid_px, bid_qty, ask_px, ask_qty | ts, symbol, update_id |
| bn_agg_trade | ts, event_ts, recv_ts, symbol, agg_id LONG, price, qty, first_trade_id LONG, last_trade_id LONG, is_buyer_maker BOOLEAN | ts, symbol, agg_id |
| bn_depth_update | ts, event_ts, recv_ts, symbol, first_update_id, final_update_id, prev_final_update_id (LONG), side SYMBOL bid/ask, price, qty | ts, symbol, final_update_id, side, price |
| bn_depth_snapshot | ts, recv_ts, symbol, snapshot_id LONG, side, level INT (1 = best), price, qty | ts, symbol, snapshot_id, side, level |
| bn_book_l2 | ts, event_ts, recv_ts, symbol, final_update_id, bid_px_1..10, bid_qty_1..10, ask_px_1..10, ask_qty_1..10, bid_qty_sum_10, ask_qty_sum_10, mid, microprice | ts, symbol, final_update_id |
| bn_mark_price | ts, recv_ts, symbol, mark_px, index_px, est_settle_px, funding_rate, next_funding_ts TIMESTAMP | ts, symbol |
| bn_collector_event | ts (local time), symbol, kind SYMBOL, detail STRING | none |

Semantics
- bn_depth_update: one row per level change of every diff received (qty 0 = level removed), written
  whether or not the local book is in sync. `ts` has only millisecond resolution, many rows share it.
- bn_depth_snapshot: full REST snapshot (1000 levels per side) at every (re)sync and every drift check.
- bn_book_l2: one row per diff applied while the book is in sync. Levels missing from a thin book are
  NULL. `mid = (bid_px_1 + ask_px_1)/2`; `microprice = (ask_px_1*bid_qty_1 + bid_px_1*ask_qty_1) / (bid_qty_1 + ask_qty_1)`.
  `*_qty_sum_10` sum the top BOOK_LEVELS (default 10) levels.
- bn_collector_event.kind: start, connect, disconnect, snapshot, resync, drift, stall, error.
