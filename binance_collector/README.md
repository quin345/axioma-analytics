# binance_collector

Collects Binance USD-M futures market data (default XAUUSDT) into the local QuestDB:
L2 depth diffs, a locally maintained order book (Binance's snapshot + `pu` chain procedure),
bookTicker, aggTrade and markPrice. Tables and columns: [SCHEMA.md](SCHEMA.md).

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
| BOOK_LEVELS | 10 | 1..10 |
| SNAPSHOT_INTERVAL_S | 900 | drift check / re-snapshot |

## Ops
    systemctl status binance-collector@XAUUSDT
    journalctl -u binance-collector@XAUUSDT -f          # JSON lines
    systemctl restart binance-collector@XAUUSDT
Unit: `deploy/binance-collector@.service` (copy to /etc/systemd/system/); optional overrides in
`/etc/binance-collector/<SYMBOL>.env`. Health in SQL:
`select kind, count() from bn_collector_event where ts > dateadd('h', -1, now()) group by kind;`
and `select median(recv_ts - ts) from bn_book_ticker where ts > dateadd('m', -5, now())`.

## Tests
    venv/bin/python -m pytest binance_collector/tests -q
