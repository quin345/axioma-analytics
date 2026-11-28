# bn-collector

Rust rewrite of the Binance USD-M futures collector (`binance_collector/`, Python) for `SINK=bus`.
A drop-in on the bus: same JetStream subjects, `Nats-Msg-Id`, envelope v1 bytes, payloads, per-stream
`(src, run, pseq)` numbering and OPS `collector_event`s, so the qdb-writer and fabric-shipper need no
change. Motivation: the 2026-11-23 burst (BTCUSDT/ETHUSDT trades about 40x) overloaded the host; the goal is
low CPU per symbol, and under overload drop-and-count instead of blocking or growing memory.

Standalone crate (no workspace at `rust/`), binary `bn-collector`, plus the tool `bn-replay`
(equivalence and benchmark harness, not needed in production).

## Build

    cd rust/bn-collector
    /root/.cargo/bin/cargo build --release        # target/release/bn-collector (target/ is gitignored)
    /root/.cargo/bin/cargo test --release

`Cargo.lock` pins every dependency; after the first fetch the build works offline
(`cargo build --release --offline`). TLS is rustls with ring (no OpenSSL, no aws-lc).

## Run (same environment as the Python unit)

    BINANCE_SYMBOLS=SOLUSDT SINK=bus NATS_URL=nats://127.0.0.1:4222 target/release/bn-collector

| env | default | |
|---|---|---|
| BINANCE_SYMBOLS | XAUUSDT | comma list (one unit per symbol in production) |
| SINK | questdb | must be `bus`; anything else exits 78 with a clear message (no direct QuestDB sink) |
| NATS_URL | nats://127.0.0.1:4222 | |
| BOOK_LEVELS | 5 | 1..5 (depth of `bn_book_l5`, unchanged) |
| BOOK_LEVELS_STORED | 5 | 5..20, Rust only. 5 = exactly the previous output. 6..20 additionally publishes `binance.book_l20` (`md.binance.book_l20.<SYMBOL>`, table `bn_book_l20`): the top N levels per side of the in-memory book (REST snapshot 1000 levels + `@depth@100ms`), one message per diff that changed any of the top N (the first after every (re)sync always) |
| BN_TRADING_SESSION | 0 | 0/1, Rust only. 1 = also subscribe to `tradingSession` (not per symbol: one message per underlying market every second). Turn it on for ONE instance per host (production: `XAUUSDT`). Two instances with it on publish the same message ids, so JetStream dedupes them within its 120 s window |
| SNAPSHOT_INTERVAL_S | 900 | REST drift check (top 20) |
| BUS_BUFFER_MSGS / BUS_BUFFER_MB | 300000 / 160 | market-data outbox bound; beyond it the NEWEST message is dropped |
| BUS_INFLIGHT_BATCHES | 4 | ack window = this x 1000 messages |
| QUESTDB_HTTP, FLUSH_INTERVAL_S, FLUSH_ROWS, QDB_SKIP_TABLES | | accepted (validated as in Python) and ignored |
| BUS_LINGER_MS | 5 | Rust only: wait up to this long for a publish batch to fill (one write for many messages) |
| BUS_DROP_EVENT_S | 10 | Rust only: at most one drop report (log + OPS event) per interval |
| STATS_INTERVAL_S | 60 | Rust only: period of the `sink stats` line |
| BUS_BATCH | 1000 | Rust only |
| BN_PUBLIC_URL / BN_MARKET_URL / BN_REST_URL | Binance | Rust only, for tests and benchmarks against a local feed |

Logs: one JSON object per line on stdout, the Python shape (`{"t": ..., "level": ..., "msg": ...}`):
`starting`, `event` (every collector event), `sink stats` every 60 s with the same keys as the Python
bus mode (`md_published`, `md_acked`, `md_dropped`, `md_buffered`, `md_dup_acks`, `md_retried`,
`md_rejected`, `md_ack_errors`, `md_ack_ms_last`, `md_inflight_batches`, `md_disconnects`,
`md_reconnects`, `md_nats_errors`, `md_connect_errors`, the same with `ops_`, and `bus_errors`), `stopped`.
Rust always prints every counter (Python omits counters that are still zero). `webapp/status.py` does not
parse collector journals (it uses systemd unit state and the newest `bn_book_ticker` row).

## Design

- One process per symbol, a **single-threaded** tokio runtime (no work stealing, no cross-core traffic).
- Tasks: `public` websocket (`<sym>@depth@100ms`, `<sym>@bookTicker`), `market` websocket
  (`<sym>@aggTrade`, `<sym>@markPrice@1s`, `<sym>@forceOrder`, and `tradingSession` with `BN_TRADING_SESSION=1`),
  one book task per symbol (REST snapshot, resync, drift check),
  one JetStream publisher per outbox (market data -> MD_BINANCE, events -> OPS: two runs, two pseq
  sequences, as in Python), a stats task and a drop reporter.
- The websocket handlers are synchronous and never await: parse once (serde, borrowed), update the
  book, encode the envelope (Python-identical JSON) and `try`-append it to a bounded outbox.
- **Drop policy:** the outbox is bounded by BUS_BUFFER_MSGS and BUS_BUFFER_MB. When full, the newest
  message is dropped and counted (`md_dropped`); its pseq is still consumed, so the loss is a visible
  `(run, pseq)` gap for the writer, exactly like a Python drop. Already queued messages are never touched,
  so per-symbol order on the bus is kept. Every BUS_DROP_EVENT_S (10 s) at most one `error` log line and
  one `collector_event` (kind `error`, detail `bus outbox full: dropped N newest messages ...`; the OPS
  schema has no dedicated kind) summarise the drops since the previous report.
- Publisher: messages go on the wire strictly in pseq order with `Nats-Msg-Id = <type>:<key>`; up to
  4000 acks pending (async-nats JetStream). Failed messages (ack timeout, no stream, disconnect) are
  retried in pseq order, same bytes (absorbed by the 120 s duplicate window); API errors drop a message
  after 20 attempts (counted `rejected`), as in Python.
- Book: ordered maps (top 5 in O(5), Python scans the whole side with heapq on every diff); the sync,
  replay, gap and top-N change rules are a line-by-line port of `book.py`.
- SIGTERM/SIGINT: stop reading, give the publishers up to 10 s to get everything acked, log `stopped`
  (`bus_unsent`), exit 0. Fatal conditions (no data for 10 min, book out of sync for 10 min) exit 1 like
  Python.

## Streams only the Rust collector has (2026-11-28)

Routing checked against the live endpoints on 2026-11-28 (the developers.binance.com page is behind a JavaScript
challenge, not readable from this host): `<sym>@forceOrder` and `tradingSession` arrive on `/market`, nothing on `/public`.
`tradingSession` sent seven markets: `EquityUpdate`, `CommodityUpdate`, `FXUpdate`, `KR_EquityUpdate`, `HK_EquityUpdate`,
`CN_EquityUpdate` and `TW_EquityUpdate`; any `*Update` with `t`/`T`/`S` and no `s` is accepted, so a new market is kept.

| type / subject | payload (key order) | clocks, key | table |
|---|---|---|---|
| `binance.forceorder`, `md.binance.forceorder.<SYMBOL>` | symbol, side (o.S), order_type (o.o), tif (o.f), qty (o.q), price (o.p), avg_price (o.ap), status (o.X), last_filled_qty (o.l), filled_qty (o.z) | ts_exch = o.T, ts_event = E; key `SYMBOL:T:E` | `bn_force_order` |
| `binance.trading_session`, `md.binance.trading_session.<MARKET>` | market (= e verbatim), session_type (S), start_ts (t, us), end_ts (T, us) | ts_exch = ts_event = E; key `MARKET:E` | `bn_trading_session`, changes only (the writer filters) |
| `binance.book_l20`, `md.binance.book_l20.<SYMBOL>` | symbol, final_update_id, bids, asks (N levels, best first) | as `book_l5`; key `SYMBOL:final_update_id` | `bn_book_l20` |

Schemas: `dataplane/schemas/<type>/v1.json`; goldens: `dataplane/tests/golden/<type>.v1.json` (`tests/extra.rs` checks the
Rust bytes against them). `tests/extra.rs::default_levels_stored_output_is_unchanged` and `tools/equivalence.py`
(Rust vs the Python collector, default settings) show the existing output is unchanged. The forceOrder messages are
new on the bus for every instance (they take md pseq numbers like any other message).

## Contract evidence

- `tests/golden.rs`: the envelopes built from the inputs of `dataplane/tests/golden_cases.py` equal
  `dataplane/tests/golden/binance.*.v1.json` byte for byte (pretty-print whitespace removed).
- `tools/equivalence.py`: feeds the same synthetic websocket/REST inputs (`tools/gen_fixture.py`: depth
  chains with stale and good snapshots, pu gaps, reconnects, thin books, unknown/other-symbol/bad
  messages, unusual number formats) to the Python modules (`tools/py_replay.py`) and to the Rust core
  (`bn-replay replay`), and diffs every published message (stream, subject, msg id, pseq, bytes):

      /root/axioma-analytics/venv/bin/python rust/bn-collector/tools/equivalence.py

  It also compares the float formatting with Python `repr` on 300 000 random doubles.
- Matched details worth knowing: Python 3.12+ `sum()` of floats is compensated (Neumaier), which changes
  `bid_qty_sum_5`/`ask_qty_sum_5` in the last digit; an empty side sums to the integer `0`; floats use
  `repr` (`2.485e-05`, `1e+16`); strings use `ensure_ascii` escapes; parse errors are reported with the
  same KeyError text because fields are read in the same order.

## Benchmarks

`tools/bench_e2e.py` runs `tools/bench_feed.py` (local fake Binance: websocket + REST, BTCUSDT-like
traffic, a 100-level depth diff every 100 ms) -> collector -> a throwaway NATS (never 4222), and
measures the collector process CPU over 40 s after a 10 s warm-up. `bn-replay bench` /
`py_replay.py --bench` measure the in-process cost only (parse + book + envelope).

Measured 2026-11-23 on this host (8 cores, load average 17-26 during the runs, so absolute numbers are
pessimistic; both sides saw the same conditions). CPU is % of one core.

| feed rate | impl | msgs/s reaching the bus | collector CPU | CPU per 10 k msgs/s | max RSS |
|---|---|---|---|---|---|
| 2 000/s | Python | 2 000 | 48 % | 241 % (241 us/msg) | 41 MB |
| 2 000/s | Rust | 1 999 | 10 % | 51 % (51 us/msg) | 8.5 MB |
| 10 000/s (feed reached 7.4-8.6 k) | Python | 695 (falls behind; 82 k dropped by its buffer) | 88 % | saturated | 277 MB |
| 10 000/s (feed reached 8.6 k) | Rust | 8 769 | 30 % | 34 % (34 us/msg) | 15 MB |

In-process only (no sockets), BTCUSDT-like mix: Rust 5.7 us/msg, Python 70 us/msg. Most of the Rust
end-to-end cost is kernel networking (one websocket frame per recv at these rates, the docker NAT on the
NATS port) and the async-nats client; the Python feed could not generate more than about 8.6 k msgs/s,
so 20 k/s was not measured.

## Deploy and production state

In production for all Binance collector instances since 2026-11-23 16:08-16:11 UTC (`binance-collector@BTCUSDT`, `ETHUSDT`,
`XAUUSDT`, `SOLUSDT`; zero systemd restarts on 2026-11-24). Binary `/usr/local/bin/bn-collector`; one template drop-in
`/etc/systemd/system/binance-collector@.service.d/rust.conf` (identical to `deploy/binance-collector-rust.conf`) applies
to every instance, including ones added later from `/admin/collectors`. BTCUSDT and ETHUSDT keep their `cpu.conf`
drop-ins (`CPUQuota=150%`).

To rebuild and install a new binary:

1. Build on the host: `cd /root/axioma-analytics/rust/bn-collector && cargo build --release --offline`.
2. Install the binary atomically:
   `install -m 755 target/release/bn-collector /usr/local/bin/bn-collector.new && mv /usr/local/bin/bn-collector.new /usr/local/bin/bn-collector`
3. `/etc/binance-collector/<SYMBOL>.env` must have `SINK=bus` (bn-collector exits 78 otherwise).
4. Restart one instance first (`systemctl restart binance-collector@<SYMBOL>`) and check:
   `journalctl -u binance-collector@<SYMBOL> -n 20 -o cat` (`starting ... "impl": "rust"`, a `snapshot` event, `sink stats` with
   `md_acked` rising and `md_dropped` 0), no rejects in the writer, `bn_book_ticker`/`bn_book_l5` keep filling.
5. Then the others.

Deploying the 2026-11-28 streams (`forceOrder`, `tradingSession`, `book_l20`): consumers first, so no consumer ever sees
an unknown type (an old bn-writer or fabric-shipper rejects it to `ops.reject.md_binance`; `tradingSession` alone is 7
messages/s):

1. Rebuild and install `bn-qdb-writer` (its README), `systemctl restart dataplane-bn-writer`; the log shows
   `tables ready: ... bn_force_order, bn_trading_session, bn_book_l20` and `last stored session of N markets loaded`.
2. `systemctl restart dataplane-fabric-shipper` (Python from the main checkout: skips the three types, `skipped_msgs`).
3. Keep a copy of the running binary (`cp /usr/local/bin/bn-collector /usr/local/bin/bn-collector.prev`), install the new
   one as above, add `BN_TRADING_SESSION=1` to `/etc/binance-collector/XAUUSDT.env` only (plus `BOOK_LEVELS_STORED=20` on
   the instances that should store 20 levels: up to one message per 100 ms diff, i.e. up to 36 000 rows/h per symbol),
   restart `binance-collector@XAUUSDT`, check `starting` (`levels_stored`, `trading_session`), `md_acked` rising,
   `bn_trading_session` (7 rows within seconds) and `bn_book_l20` if enabled; then the other instances.

Rollback of these streams: `mv /usr/local/bin/bn-collector.prev /usr/local/bin/bn-collector` and restart the instances
(collectors first, then the writer if it is rolled back too); the new tables stay (harmless, TTL 47 h).

Rollback to the Python collector: remove the `rust.conf` drop-in, `systemctl daemon-reload`, `systemctl restart
binance-collector@<SYMBOL>`: the unchanged Python unit runs again. A restart (either way) starts a new run id, like any
restart; message ids are identical, so overlapping replays dedupe.
