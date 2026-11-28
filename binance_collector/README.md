# binance_collector

Collects Binance USD-M futures market data (default XAUUSDT) into the local QuestDB:
a top-5 order book (`bn_book_l5`, from a locally maintained full book: Binance's snapshot + `pu`
chain procedure, fed by the depth diffs, which are not stored), bookTicker, aggTrade and markPrice.
The same shape applies to every symbol (XAUUSDT, XAGUSDT, PAXGUSDT, XAUTUSDT, BTCUSDT). Tables and columns: [SCHEMA.md](SCHEMA.md).

**Rollback collector only.** Production runs the Rust `rust/bn-collector`. The streams added there on 2026-11-28
(liquidations `<symbol>@forceOrder` -> `bn_force_order`, the per-host `tradingSession` -> `bn_trading_session`, the
optional top-20 book `BOOK_LEVELS_STORED` -> `bn_book_l20`) are deliberately **not** ported here: a rollback to this
collector stops those three tables (and ignores `BN_TRADING_SESSION` / `BOOK_LEVELS_STORED`); everything else is unchanged.

Two websocket connections (Binance split them): `/public` (depth@100ms, bookTicker) and `/market`
(aggTrade, markPrice@1s). Each reconnects with exponential backoff + jitter, proactively every 23 h,
and on a 60 s stall (no message, or no depth). A `pu` gap logs a `resync` event and re-snapshots; a
REST snapshot every SNAPSHOT_INTERVAL_S is compared with the local top 20 levels (`drift` event).
Writes are batched (250 ms / 5000 rows) in a worker thread so the read loop never blocks; if QuestDB is
down rows queue (max 2M, then oldest are dropped and counted). Failing for more than 10 min exits 1.

## Run
    cd /root/axioma-analytics
    venv/bin/python -m binance_collector          # needs QuestDB on QUESTDB_HTTP

| env | default | |
|---|---|---|
| BINANCE_SYMBOLS | XAUUSDT | comma list |
| QUESTDB_HTTP | http://127.0.0.1:9000 | ILP over HTTP + /exec |
| BOOK_LEVELS | 5 | 1..5 (levels of `bn_book_l5`) |
| SNAPSHOT_INTERVAL_S | 900 | drift check / re-snapshot |
| SINK | questdb | `questdb` (direct, today) \| `both` (also publish to the NATS bus: P3 parallel run) \| `bus` (bus only, `dataplane.qdb_writer` writes QuestDB) |
| NATS_URL | nats://127.0.0.1:4222 | bus (SINK both/bus) |
| QDB_SKIP_TABLES | empty | comma list of tables the direct QuestDB sink does not write (bus publishing unaffected); logged at start, skipped rows counted as `qdb_skipped` in `sink stats`. No longer needed for `bn_depth_update` (no longer written at all). Rollback: unset and restart |
| BUS_BUFFER_MSGS / BUS_BUFFER_MB | 300000 / 160 | bounded publish buffer, oldest dropped beyond it |
| BUS_INFLIGHT_BATCHES | 4 | publish batches (1000 messages) awaiting acks at once; wire order is unchanged |
| FLUSH_INTERVAL_S / FLUSH_ROWS | 1.0 / 5000 | direct QuestDB sink: flush every interval or once this many rows wait; rows are sorted by (table, ts) before sending |

Bus mode: see `dataplane/README.md` (P3 and DEPLOY). `bn_book_l5` is published as its own type
(`binance.book_l5`; `bn_depth_update` and `bn_book_l2` are no longer produced); counters are logged every 60 s (`sink stats`). Rollback is `SINK=questdb` and a restart.

## Ops
    systemctl status binance-collector@XAUUSDT
    journalctl -u binance-collector@XAUUSDT -f          # JSON lines
    systemctl restart binance-collector@XAUUSDT
Unit: `deploy/binance-collector@.service` (copy to /etc/systemd/system/); optional overrides in
`/etc/binance-collector/<SYMBOL>.env`. Health in SQL:
`select kind, count() from bn_collector_event where ts > dateadd('h', -1, now()) group by kind;`
and `select median(recv_ts - ts) from bn_book_ticker where ts > dateadd('m', -5, now())`.

## Tests
    venv/bin/python -m pytest binance_collector/tests dataplane/tests -q
