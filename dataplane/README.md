# dataplane: bus library, Python sinks and tools

The data platform's bus layer, described in [`docs/DATA_PLATFORM.md`](../docs/DATA_PLATFORM.md): the NATS JetStream
bus, event envelope v1, JSON Schemas, publisher, consumer base class, row builders, the Python writer for OPS, the
Fabric shipper, the P9 retention tools and the gate checkers.

**What runs in production (2026-11-24).** Collectors publish to the bus only. Market data is written to QuestDB by the
Rust `bn-qdb-writer` (units `dataplane-bn-writer` for MD_BINANCE and `dataplane-ct-writer` for MD_CTRADER; see
[`rust/bn-qdb-writer/README.md`](../rust/bn-qdb-writer/README.md)); the Python `qdb_writer.py` handles **OPS only**
(`bn_collector_event`, `WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER`). The collectors are the Rust `bn-collector`
(Binance) and `ct-collector` (cTrader); the Python collectors are rollback-only. `fabric_shipper.py` ships MD_BINANCE,
MD_CTRADER and OPS to Fabric. QuestDB keeps 48 h (P9). The Eventstream / `es_forwarder` path was never put in
production and is retired. The Python row builders here are the reference the Rust writer is tested against.

```
dataplane/
  envelope.py     envelope v1 (section 5): wire format, Nats-Msg-Id, validation (ts_exch range, ts_recv)
  types.py        event type -> stream and subject (md.<venue>.<kind>.<instrument>)
  schemas/        JSON Schema per type: schemas/<type>/v<sv>.json (+ schemas/envelope/v1.json)
  adapters.py     source message -> (type, key, payload, clocks): Binance ws/REST, cTrader aggregate
  rows/           envelope -> QuestDB rows (questdb.py, ilp.py) and Arrow tables for Fabric (arrow.py)
  publisher.py    async publisher with bounded retry buffer, JetStream acks, metrics
  consumer.py     pull-consumer base class, at-least-once, gap detection, lag metrics
  pull.py         lean pull client used by the consumer (about 3x cheaper per message than nats-py fetch)
  gaps.py         (src, run, pseq) gap detector
  streams.py      stream and consumer definitions + idempotent provisioning
  qdb_writer.py   Python bus -> QuestDB writer; in production OPS only (python -m dataplane.qdb_writer); MD_BINANCE and
                  MD_CTRADER are rollback paths (the Rust writer owns them)
  check_p3.py     P3 gate checker bn_* vs shadow bn_*_v2 (the shadow tables no longer exist; kept as a tool)
  es_forwarder.py unused: MD_CTRADER ctrader.depth -> Eventstream (never installed, Eventstream retired)
  check_p5.py     P5 gate checker agg_dom (Kusto) vs ct_depth; lists streams without agg_dom rows as "no reference"
                  (every live stream now); kept as a tool
  kql.py          read-only Kusto client for check_p5 (settings from the repo .env)
  fabric_shipper.py  durable consumers MD_BINANCE + MD_CTRADER + OPS -> Fabric market.* (python -m dataplane.fabric_shipper)
  check_p4.py     P4: gate checker QuestDB bn_* vs Fabric market.* hourly (python -m dataplane.check_p4)
  p9.py           P9: retention rule, Fabric coverage check, QuestDB admin client (dry-run safe), table registry
  qdb_retention.py  P9: wall-clock backstop + Fabric-checked whole-table drops (python -m dataplane.qdb_retention)
  qdb_recreate.py P9: rebuild one table as PARTITION BY HOUR TTL 47 HOURS WAL (python -m dataplane.qdb_recreate)
  check_p9.py     P9: gate checker (python -m dataplane.check_p9)
  tools/          provision, status, soak, restart-test, ship_durable (shipper durable at a chosen sequence),
                  ship_bench (shipper bus-side throughput), replay_legacy (one-off depth/L2 replay)
  tests/          offline pytest (no NATS needed); golden samples in tests/golden/
```

## NATS container: install and rollback

Image `nats:2.15.2` (published 2026-11-06; 2.15.3 is newer than the 2-week rule). Config:
[`deploy/nats/nats-server.conf`](../deploy/nats/nats-server.conf). Data: `/var/lib/nats` (host volume).
Ports 4222 (clients) and 8222 (monitoring) are published on **127.0.0.1 only**; no auth is configured,
so never publish them wider without adding an `authorization` block.

```bash
# install / refresh (idempotent; keeps the data): config -> /etc/nats, container `nats`
sudo deploy/nats/run.sh
# the container, as run.sh starts it:
docker run -d --name nats --restart unless-stopped -m 1g --cpus 2 -e GOMEMLIMIT=768MiB \
  --log-opt max-size=50m --log-opt max-file=3 \
  -p 127.0.0.1:4222:4222 -p 127.0.0.1:8222:8222 \
  -v /var/lib/nats:/data -v /etc/nats/nats-server.conf:/etc/nats/nats-server.conf:ro \
  nats:2.15.2 -c /etc/nats/nats-server.conf

venv/bin/python -m dataplane provision      # create/update streams and consumers (idempotent)
venv/bin/python -m dataplane status         # streams, consumers, pending, bytes, disk
curl -s 127.0.0.1:8222/jsz | head           # server view

# rollback (nothing depends on it in P2): remove the container, keep or delete the data
docker rm -f nats
sudo rm -rf /var/lib/nats /etc/nats          # only if the data is not needed
```

The image is a scratch image (no shell, so no `docker exec nats nats ...`): inspect with `docker logs nats`,
`docker stats nats`, `python -m dataplane status` and the monitoring port
(`curl -s '127.0.0.1:8222/jsz?streams=true&consumers=true&config=true'`). Every collector, writer and the shipper
depend on it: stopping it stops ingest, and the `docker rm` rollback above is only valid for a host where nothing
publishes to it.

Limits (conf): `max_file_store` 240 GB (the streams' `max_bytes` are reserved up front: MD_BINANCE 200 + MD_CTRADER 10
+ OPS 1 + TR 2 = 213 GB, the rest is headroom for the temporary 4 GB `SOAK` stream; on-disk use is about a fifth of
the logical limits because of s2 compression), `max_memory_store` 128 MB (unused), `sync_interval` 10 s.

## Streams and consumers (section 3.1)

| Stream | Subjects | Limits (code, `streams.py`) | Consumers (durable, pull, explicit ack unless noted) |
|---|---|---|---|
| `MD_CTRADER` | `md.ctrader.>` | file, s2, 72 h, **10 GB**, discard old, dup window 2 min | provisioned: `qdb_writer` (ack_wait 30 s, max_ack_pending 20 k; Python, idle since 2026-11-24 00:14, rollback only; pending only grows), `fabric_shipper` (600 s, 500 k). Created by the Rust writer, not by `provision`: `ct_writer` (deliver new, AckAll) |
| `MD_BINANCE` | `md.binance.>` | same, **150 GB in code, 200 GiB live** | none provisioned. `bn_writer` is created by the Rust writer (deliver new, AckAll); `fabric_shipper` was created with `dataplane.tools.ship_durable` at sequence 227657337 |
| `OPS` | `ops.>` | 7 d, 1 GB | `qdb_writer` (filter `ops.*.collector_event.>`), `fabric_shipper` |
| `TR` | `tr.>` | 7 d, 2 GB | `qdb_writer`, `fabric_shipper`; the stream is empty (the trade-warehouse sync writes QuestDB and Fabric directly) |

`es_forwarder` (`dataplane/es_forwarder.py`) is no longer provisioned on `MD_CTRADER`.

**MD_BINANCE limit, code versus live.** The live limit was raised by hand to 200 GiB on 2026-11-24 (it was full and
discarding the oldest); `deploy/nats/nats-server.conf` already sets `max_file_store` for it, but `streams.py:36` still
says 150 GB. `provision` compares `max_bytes` and would lower the live stream: change the code value before running
`provision` again. Live read on 2026-11-24 (monitor): MD_BINANCE 200 GiB limit, 72 h, 200 GiB used, 401.8 M messages,
so the byte limit, not the age limit, bounds its replay window; MD_CTRADER 4.75 GiB of 10 GiB used.

`provision` creates what is missing and updates what differs. It never deletes anything.

## Event types

| type | stream | key | row tables (QuestDB) |
|---|---|---|---|
| `binance.book_ticker` | MD_BINANCE | `<SYMBOL>:<u>` | `bn_book_ticker` |
| `binance.agg_trade` | MD_BINANCE | `<SYMBOL>:<a>` | `bn_agg_trade` |
| `binance.mark_price` | MD_BINANCE | `<SYMBOL>:<E>` | `bn_mark_price` |
| `binance.depth_snapshot` | MD_BINANCE | `<SYMBOL>:<lastUpdateId>:<ts_recv>` | `bn_depth_snapshot` (one row per level, top 5 per side) |
| `binance.book_l5` | MD_BINANCE | `<SYMBOL>:<u>` | `bn_book_l5` (top 5 levels, derived by the collector, only when they changed) |
| `binance.collector_event` | OPS | `<symbol>:<kind>:<ts_recv>` | `bn_collector_event` (the planned rename to `ops_collector_event` is not part of the P9 build) |
| `ctrader.depth` | MD_CTRADER | `<account>-<symbolId>-<eventSeq>` (= `eventId`) | `ct_depth` |
| `ctrader.spot` | MD_CTRADER | `<account>-<symbolId>-<ts_exch_ms>-<seq>` | `ct_spot` |

`binance.depth_update` and `binance.book_l2` are retired (2026-11-21, the market-data shape is top 5 levels + trades):
the collector no longer publishes them, `types.LEGACY` keeps them decodable for messages still retained in the stream,
and the writer acks and skips them (no row builder, `skipped_msgs`). `binance.depth_snapshot` keeps schema v1 (its
`bids`/`asks` arrays are simply 5 long now); `binance.book_l5` is a new type at v1.

Row builders are pure: `rows.qdb_rows(env)` gives rows byte-identical to what `binance_collector`
writes today (tests compare against `binance_collector.parse` and `binance_collector.sink`).
`rows.arrow.to_arrow(table, rows)` gives the Fabric column layout. `names=` maps to shadow tables
(`bn_*_v2` in P3). `rows.questdb.DDL` has the new `ct_depth` / `ct_spot` tables (not executed in P2).

Decisions made where the doc is silent (all additive, none contradicts it):

- `binance.mark_price`: `ts_exch = ts_event = E`. Binance `T` is the next funding time, so it is carried
  as payload `next_funding_ts`; today's row `ts` is `E`.
- `binance.book_ticker` / `agg_trade`: `ts_exch = T`, `ts_event = E`, as in `parse.py`.
- `ctrader.depth`: payload is exactly the former Event Hub body (kept so the unused es-forwarder could re-send it unchanged);
  `ts_exch` is the last spot timestamp, `ts_exch_src = "last_spot"`; `ts_recv` lives in the envelope.
  No `ts_recv` column was added to `agg_dom` (moot after the retirement).
- `ctrader.spot` has no natural sequence, so the collector keeps a per-stream counter `seq`.
- `binance.book_l5` is a bus type (successor of `book_l2`, decision of P3, docs/DATA_PLATFORM.md section 4): the
  collector derives it from its synced book and publishes a message per applied depth diff that changed the top 5
  prices or quantities (and the first after every (re)sync), so consumers stay stateless.
- QuestDB/ILP column names for the existing `bn_*` tables stay `event_ts` / `recv_ts`. The new tables
  and all Fabric tables use `ts_event` / `ts_recv` (section 3.2 naming).

## Publisher (for collectors)

```python
pub = Publisher("binance-collector@XAUUSDT")        # run = uuid4 per process, pseq +1 per message
await pub.start()                                   # never raises; NATS down only delays publishing
pub.publish_event(adapters.binance_from_ws(raw, recv_ns)[0], recv_ns // 1000)   # sync, O(1), never blocks
...
left = await pub.close(timeout=10)                  # best-effort drain
```

- `publish()` stamps the envelope and appends to a bounded buffer (default 1 M messages / 768 MB);
  a background task drains it in batches of 500 with JetStream acks and `Nats-Msg-Id`.
- NATS down, slow or restarting: messages stay buffered and are retried in order with the same bytes.
  A retry after a lost ack is absorbed by the duplicate window (counted as `dup_acks`).
- Only beyond the bound is the **oldest** message dropped (`dropped` counter + log). pseq is assigned
  before buffering, so a drop is visible downstream as a `(run, pseq)` gap.
- Metrics: `published`, `acked`, `dup_acks`, `retried`, `dropped`, `rejected`, `ack_errors`,
  `connect_errors`, `disconnects`, `reconnects`, gauges `buffered`, `ack_ms_last`.
- Not thread-safe; call it from the event-loop thread.

### Collectors on the bus

- **Rust (production):** `rust/bn-collector` and `rust/ct-collector` carry their own copy of the publisher
  (`bus.rs` / `nats.rs`): same subjects, `Nats-Msg-Id`, envelope bytes and per-stream `(src, run, pseq)` as this
  `Publisher` (golden tests compare byte for byte). They are bus-only (`SINK=bus`); a full outbox drops the NEWEST
  message and counts it (`md_dropped` / `depth_dropped`), visible downstream as a `(run, pseq)` gap.
- **Python (rollback only):** `binance_collector/` uses `Publisher` directly; `ctrader_collector/` bridges the Twisted
  reactor to an asyncio loop in a daemon thread (`collector/bus_sink.py`, hand-off deque 20 000, `flush()` as health check).

## Consumer base class (sinks)

`Consumer(js, stream, durable, sink, nc=nc)`; `await consumer.run()`; `consumer.stop()` for a graceful stop
(the batch in flight is finished and acked first).

- Pull consumer, batch fetch (default 500). A batch is acked **only after** `sink.write(envs)` returned;
  if it raises, the batch is nak'ed with backoff and nothing is acked. A crash can only cause a redelivery.
- Sink contract (idempotent): `write(envs)` must be safe to repeat for any of the same envelopes. Use the
  natural keys: `rows.KEYS` (QuestDB `DEDUP UPSERT KEYS`), the Fabric PK (`rows.arrow.SPECS[t].pk`),
  `env.msg_id` for whole messages. It must return only when the data is durable in the sink.
- Invalid messages (`envelope.validate`: missing fields, `ts_recv` missing, `ts_exch` null or out of range)
  are copied to `ops.reject.<stream>` with the reason, then acked.
- Gap detection by `(src, run, pseq)` (`gaps.GapTracker`): gaps, late arrivals and duplicates are counted
  and logged.
- Metrics: `fetched`, `processed`, `rejected`, `redelivered`, `sink_errors`, `gaps`, `gap_msgs`, `late`,
  `dups`; gauges `num_pending`, `num_ack_pending`, `ack_floor_age_s`, `lag_ms_last`, `recv_lag_ms_last`.
- Several instances may share one durable (JetStream distributes the messages); the soak uses two.

## Tools

```bash
nice -n 10 venv/bin/python -m dataplane soak --rate 10000 --seconds 120      # 4 publishers, 2 consumers
nice -n 10 venv/bin/python -m dataplane restart-test --rate 2000 --seconds 60
venv/bin/python -m dataplane status [--json]
```

`soak` and `restart-test` use a throw-away stream `SOAK` (subject `soak.>`, never the production
streams) and abort if the 1-minute load average exceeds `--max-load` (default 30) or MemAvailable drops
below 3 GB. The verdict comes from a delivery log written by the consumer before it acks: loss, redelivered
duplicates (the same stored message delivered again, expected after a kill), messages stored twice (must be
0 inside the duplicate window) and publish-to-consume latency (`ts_pub` to the sink call, first deliveries).
`restart-test` SIGKILLs the nats server process at 25 % of the run (the container must come back through
its restart policy) and SIGKILLs a consumer at 60 %.

## P3: Binance via the bus

```
bn-collector (Rust, SINK=bus)  -->  NATS MD_BINANCE (markets, book_l5, snapshots) + OPS (collector events)
                                          |  MD_BINANCE: durable bn_writer         |  OPS: durable qdb_writer
                                          v                                         v
                        bn-qdb-writer (Rust)  -->  QuestDB bn_*      dataplane.qdb_writer (Python)  -->  bn_collector_event
                                    (+ dp_gap, dp_visibility, dp_writer_event)
```

**Collector.** The Rust `bn-collector` (`rust/bn-collector/README.md`) is bus-only. The Python `binance_collector`
(rollback only) has `SINK` = `questdb` (default; no NATS import), `both` or `bus`; `publish` appends to a bounded
buffer (`BUS_BUFFER_MSGS` 300 k / `BUS_BUFFER_MB` 160) so the websocket read loop never waits for NATS. `src` =
`binance-collector@<SYM>`. Market data and events use two publishers (own `run`, own `pseq`). Counters are logged every
60 s as `sink stats`. The publisher keeps up to `BUS_INFLIGHT_BATCHES` (4) batches of 1000 in flight, strictly in
order; after a failure the failed messages are re-sent in pseq order (a late retry shows as `gap` then `late`, never a
false loss).

**Python writer** (`python -m dataplane.qdb_writer`, unit `deploy/dataplane-qdb-writer.service`). In production it
consumes `OPS` only (`/etc/dataplane/qdb-writer.env`: `TABLE_SUFFIX=`, `WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER`).
Linger batching: the consumer collects fetches for `QDB_LINGER_MS`, the sink sorts each table by `ts` and POSTs one request
(one WAL commit) per table, and only after every POST succeeded are the JetStream messages acked; a failure naks them all
(replays are idempotent through the dedup keys). Metrics: `commits.<table>` counters, `batches`, `write_ms_last`,
`visible_ms_last`. For MD_BINANCE and MD_CTRADER it is the rollback path: remove the stream from
`WRITER_EXCLUDE_STREAMS` and restart (the Python durable `MD_BINANCE/qdb_writer` no longer exists and must be created
at the end of the stream first, see "Rollback" in `rust/bn-qdb-writer/README.md`; `MD_CTRADER/qdb_writer` still exists).

| env | default | |
|---|---|---|
| `TABLE_SUFFIX` | empty (the unit sets `_v2`; the live env file overrides it to empty) | physical table = `TABLE_PREFIX` + `bn_x` + `TABLE_SUFFIX` |
| `TABLE_PREFIX` | empty | scratch tests (`zz_p3_`) |
| `NATS_URL`, `QUESTDB_HTTP` | `nats://127.0.0.1:4222`, `http://127.0.0.1:9000` | |
| `WRITER_CONSUMERS` | `MD_BINANCE:qdb_writer,OPS:qdb_writer,MD_CTRADER:qdb_writer` | `stream:durable` pairs |
| `WRITER_EXCLUDE_STREAMS` | empty | streams left out of `WRITER_CONSUMERS`; live: `MD_BINANCE,MD_CTRADER` |
| `GAP_GRACE_S` | 30 | a pseq hole is confirmed (logged, `dp_gap`) only if still open after this |
| `QDB_LINGER_MS` | 150 | fetches are collected for this long and written as one ILP request per table, sorted by `ts`, then acked; 0 = write and ack per fetch |
| `QDB_BATCH_ROWS` | 20000 | rows per ILP request; also the message cap that flushes early (at most 15 000, below the durable's `max_ack_pending` 20 000) |
| `PROBE_INTERVAL_S` | 2 | visibility probe (0 = off) |
| `QDB_SKIP` | empty | comma list of `<SYMBOL>:<table>`: those rows are not written, the message is still acked (counted as `skipped_rows`) |

- Creates its tables at start (`CREATE TABLE IF NOT EXISTS`, DDL of `binance_collector/schema.py` / `rows.questdb.DDL`,
  all `PARTITION BY HOUR TTL 47 HOURS`). `bn_collector_event` has `DEDUP UPSERT KEYS(ts, symbol, kind)`.
- A batch is acked only after QuestDB answered 2xx. A 4xx (QuestDB refuses a row) is bisected down to the offending rows,
  which are logged and counted (`bad_rows`).
- `dp_gap (ts, src, run, from_pseq, to_pseq)`: pseq ranges missing for longer than `GAP_GRACE_S`. A gap that spans a
  writer restart is not seen (the tracker is in memory).
- Visibility: every `PROBE_INTERVAL_S` the writer polls QuestDB for the last row it wrote and stores `now - recv_ts` in
  `dp_visibility (ts, target, recv_ts, latency_us)`.
- Lag metrics: a `metrics {...}` log line every 10 s.
- `OPS/qdb_writer` has the consumer filter `ops.*.collector_event.>`: otherwise it would receive `ops.reject.*` and
  re-reject its own rejects.

**Gate checker** (`python -m dataplane.check_p3 --hours 48 [--since ISO] [--suffix _v2] [--require-restarts]`), exit
0 = pass, 1 = a check failed, 2 = could not run. It compares `bn_x` with the shadow tables `bn_x_v2` (counts per minute,
dedup key sets by SQL `EXCEPT`, visibility p99 < 500 ms, no `dp_gap`, restarts). The P3 gate passed on 2026-11-21
17:52-18:11 and the shadow tables were dropped; the tool is kept for a future shadow run.

**Market-data shape since 2026-11-21 (owner decision, all symbols): top 5 book levels + trades.** `bn_depth_update`
and `bn_book_l2` are no longer emitted; `bn_book_l5` (5 levels, a row only when the top 5 changed) replaces
`bn_book_l2`; `bn_depth_snapshot` keeps the top 5 levels per side. Old `bn_depth_update` / `bn_book_l2` tables age out
or are dropped with `qdb_retention --drop-table`.

## Binance rollback to the Python collector and writer

The P3 shadow run and cutover (2026-11-21) and the Rust cutover (2026-11-23) are done; their step-by-step runbooks
are not repeated here (the Rust writer's is in `rust/bn-qdb-writer/README.md`, the Rust collector's in
`rust/bn-collector/README.md`). The Python path is kept for rollback:

```bash
# collector: remove the Rust drop-in, the unchanged Python unit runs again (SINK=bus in /etc/binance-collector/<SYMBOL>.env)
sudo rm /etc/systemd/system/binance-collector@.service.d/rust.conf && sudo systemctl daemon-reload
sudo systemctl restart binance-collector@XAUUSDT
# writer: see "Rollback" in rust/bn-qdb-writer/README.md (re-create the Python MD_BINANCE/qdb_writer durable,
# take MD_BINANCE out of WRITER_EXCLUDE_STREAMS, restart dataplane-qdb-writer, disable dataplane-bn-writer)
```

The python collector's `SINK=questdb` mode (direct QuestDB writes, no bus) still exists in code but is not a supported
rollback target for the live platform: the bots, export and Fabric shipping read what the bus delivers.

## P4: the Fabric shipper

`fabric_shipper.py` (`python -m dataplane.fabric_shipper`) is a durable consumer `fabric_shipper` on MD_BINANCE, MD_CTRADER and
OPS (`SHIP_STREAMS`; TR joins at P7a). Every `SHIP_INTERVAL_S` (60, D2) or `SHIP_MAX_MSGS`
(100 000) it turns the collected envelopes into Arrow tables (the same row builders as the qdb-writer plus
`rows/arrow.py`) and bulk-copies them, one thread and connection per table, into the PK rowstore tables of the P1 dump
(`market.bn_book_ticker`, `bn_agg_trade`, `bn_depth_snapshot`, `bn_mark_price`; `bn_book_l5` is created at start-up with
the same PK / `IGNORE_DUP_KEY` / PAGE style). Column names are the dump's (`event_ts`, `recv_ts` for bn_*).
Only after every copy and the upsert of `meta.ship_offset(stream, consumer, last_seq, last_ts, rows, updated_at)` has
succeeded is the batch acked; any failure naks it with a growing delay (5 s .. 60 s) and nothing is acked.
Transient Fabric errors (40197, 40613, link failures, throttling) are retried with backoff first (`SHIP_RETRIES`).

Idempotency: the PK with `IGNORE_DUP_KEY` drops replayed rows (a redelivery after a crash between copy and ack).
`market.bn_collector_event` is a heap in the dump (no natural key), so its rows go in through
`INSERT ... WHERE NOT EXISTS` on (ts, symbol, kind, detail), one statement per row (a few hundred events a day).
`meta.ship_offset.rows` counts rows submitted, so a replay counts twice; it is a progress figure, not a row count.

Start point of a durable: `provision` creates `fabric_shipper` with `deliver_policy=all` (everything the stream retains).
When Fabric already holds most of it, create the durable at a chosen sequence first with
`python -m dataplane.tools.ship_durable --stream MD_BINANCE --start-seq N [--apply]` (N = `last_seq + 1` from
`meta.ship_offset`; dry run without `--apply`): this is how MD_BINANCE shipping was resumed on 2026-11-24 01:11 UTC.
`--backfill-from ISO` (or `SHIP_BACKFILL_FROM`) makes the shipper exit 3 if a fresh consumer's stream no longer reaches
back that far.

Production state: `SHIP_STREAMS=MD_BINANCE,OPS,MD_CTRADER` (`/etc/dataplane/fabric-shipper.env`, template
`deploy/dataplane-fabric-shipper.env.example`), `Nice=19` drop-in, 60 s or 100 000 messages per batch. The P4 gate has
not passed (`docs/DATA_PLATFORM.md` section 14.2).

Gate checker: `python -m dataplane.check_p4 --hours 72 [--suffix ""] [--since ISO]` compares hourly counts of QuestDB
`bn_*<suffix>` and Fabric `market.*` over [now - hours, now - SHIP_INTERVAL_S - margin) and prints `meta.ship_offset`.
`--since` is the forced-stop test: it also compares per minute from that time on and requires MD_BINANCE `last_ts`
within `--lag-s` of the window end. Exit 0 pass, 1 mismatch, 2 failed to run.

## DEPLOY (P4)

Installed and running since 2026-11-21; the steps stay as the install, check and rollback reference. All commands from
`/root/axioma-analytics`. Nothing is installed or started by merging.

```bash
# 1. install and start (first start works through the whole retained backlog: about 16 M messages at 100 % of one core)
sudo cp deploy/dataplane-fabric-shipper.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now dataplane-fabric-shipper
journalctl -u dataplane-fabric-shipper -n 30 --no-pager      # "deliver_policy=all, retained from seq ...", "starting"
journalctl -u dataplane-fabric-shipper -f | grep metrics     # per stream: rows, batches, ship_lag_s_last, c.num_pending falling
# optional guard on the first start: SHIP_BACKFILL_FROM=2026-11-21T13:00:00Z in /etc/dataplane/fabric-shipper.env

# 2. progress in Fabric (meta.ship_offset) and the bus
venv/bin/python -m dataplane status                          # fabric_shipper pending -> 0, ack pending small

# 3. gate (3 days after the start): hourly counts equal
venv/bin/python -m dataplane.check_p4 --hours 72
# QuestDB tables still bn_*_v2 (before the P3 cutover): add --suffix _v2

# 4. forced-stop test: stop for 2 h, start, wait for the catch-up, then check from the stop time
sudo systemctl stop dataplane-fabric-shipper      # note the UTC time, e.g. 2026-11-24T09:00:00Z
# ... 2 h later
sudo systemctl start dataplane-fabric-shipper
venv/bin/python -m dataplane.check_p4 --since 2026-11-24T09:00:00Z   # after ship lag is back to ~1 min

# rollback: stop the service; the bus keeps up to 72 h (MD_BINANCE: bounded by its byte limit) and Fabric keeps what was shipped
sudo systemctl disable --now dataplane-fabric-shipper
```

Bad data in a batch (a permanent Fabric error) blocks that stream: the shipper keeps naking and logging
`fabric copy of <table> failed`, because acking would lose data silently. Fix the cause (usually a column that is too
narrow: `ALTER TABLE ... ALTER COLUMN`) and the next redelivery succeeds. Alert on `ship_lag_s_last` > 900 and on `copy_errors`.

## P5: cTrader via the bus

```
ct-collector (Rust, SINK=bus)  -->  NATS MD_CTRADER  md.ctrader.depth.<broker>.<account>.<symbolId>  (ctrader.depth)
                                                      md.ctrader.spot.<broker>.<account>.<symbolId>   (ctrader.spot)
                                          | durable pull consumers
                      ct_writer (bn-qdb-writer, WRITE_CTRADER=1) --> QuestDB ct_depth / ct_spot (HOUR, TTL 47 HOURS, DEDUP)
                      fabric_shipper                              --> Fabric market.ct_depth / market.ct_spot
```

There is no Event Hub / Eventstream leg (retired 2026-11-23, `docs/DATA_PLATFORM.md` section 13). Collected today:
icmarketssc 48449283 (XAUUSD, EURUSD), icmarketssc 21643149 (GBPUSD), acgmarkets 49208255 (NAS100.pro, US500.pro,
USOIL.pro): six instances, all the Rust `ct-collector` (`rust/ct-collector/README.md`).

**Collector.** The Rust `ct-collector` is bus-only (`SINK=bus`; any other SINK exits 78). The Python collector
(`ctrader_collector/`, rollback only) has `SINK` = `eventhub` (default), `both` or `bus`; only `bus` is meaningful now.
A NATS outage only buffers (`BUS_FATAL_SECONDS`, default 0 = never fatal).

- `ts_recv` (D5): `time.time_ns()//1000` taken first in `on_depth` / `on_spot`; integer microseconds in the envelope.
- Payload = the former Event Hub body verbatim: same keys in the same order, the levels keep cTrader's raw integers
  (prices stay raw x 1e5 in `ct_depth`, as `webapp/depth_source.py` expects).
- Spot: one message per `ProtoOASpotEvent` with a timestamp; `bid`/`ask` null when cTrader omitted them; `seq` per stream
  starts at wall-clock us (unique across restarts, like `eventSeq`).

**Writers.** `ct_depth` / `ct_spot` are created by the Rust `dataplane-ct-writer` (and by the Python writer when it
consumes MD_CTRADER): `PARTITION BY HOUR TTL 47 HOURS WAL DEDUP UPSERT KEYS(ts, account, symbol_id, event_seq | seq)`.
`TABLE_SUFFIX` never applies to the ct tables (`TABLE_PREFIX` does). Visibility probe on `ct_depth` too
(`dp_visibility.target = 'ct_depth'`).

**Fabric**: `rows.arrow.SPECS` `ct_depth` PK is `(account, symbol_id, ts, event_seq)`. Section 3.2 of the design said
`(account, symbol_id, event_seq)`, but agg_dom history before the 2026-11-20 collector fix reused `eventSeq` after
every restart (acgmarkets 136: 465 756 reused values; icmarkets 114: 741 176), so IGNORE_DUP_KEY would have dropped
real events. The fabric-shipper builds the DDL from this spec; the history loader uses the shipper's DDL.

**Gate checker** `python -m dataplane.check_p5 [--hours 20] [--since ISO] [--streams ...] [--baseline-since ISO --baseline-until ISO]`,
exit 0 pass / 1 fail / 2 could not run: `counts` (per stream and minute, distinct agg_dom eventIds == ct_depth rows),
`keys` (eventSeq sets per stream, hourly chunks), `lag`. Streams with no agg_dom rows in the window are listed as
`no reference` with their ct_depth row count and are not compared; a stream that has agg_dom rows but no ct_depth rows
still fails; if no stream of the window has a reference the result is FAIL (`reference`). Since the Event Hub ingestion
stopped (2026-11-23) every live stream is "no reference" (account 48449283 never had agg_dom rows), so the tool cannot
pass a gate; it is kept for history checks.

**History loader** `python -m tools.fabric_sink.ct_depth_history` (Kusto agg_dom to market.ct_depth): one Kusto
query and one Arrow bulk copy per UTC hour, no deletes (IGNORE_DUP_KEY), per-day verification per stream (distinct
`(eventSeq, timestamp)` in agg_dom == rows in Fabric) into `meta.load_log` (`source = 'kusto.agg_dom'`). Rows with a
null / pre-2015 timestamp are skipped and counted. `--verify-only` re-checks without writing. `agg_dom` history
2026-11-05 to 2026-11-22 is in `market.ct_depth` (verified, `docs/DATA_PLATFORM.md` section 13).

**Rollback.** Collector: remove `/etc/systemd/system/ctrader-collector@.service.d/rust.conf`, `systemctl daemon-reload`,
restart the instances (the Python collector runs again; `SINK=bus` in the env files). Writer: set
`WRITER_EXCLUDE_STREAMS=MD_BINANCE` in `/etc/dataplane/qdb-writer.env`, restart `dataplane-qdb-writer` (it resumes
`MD_CTRADER/qdb_writer` from its cursor, which still exists), then `systemctl disable --now dataplane-ct-writer`
(restart the Python writer first so there is no hole). Do not return an instance to `SINK=eventhub` or `both`: the Event
Hub path is retired.

## P9: QuestDB is a <= 48 h hot store

Decision D8 (owner, 2026-11-21; the horizon was 24 h / `TTL 23 HOURS` until the same day, then the owner raised it to
48 h): every QuestDB table is `PARTITION BY HOUR TTL 47 HOURS WAL`, plus a wall-clock backstop. One constant,
`dataplane/p9.py` `QDB_RETENTION_HOURS = 48` (`TTL_H = KEEP_H = 47`), drives the DDL, the backstop, the gate and the
scorecard sync; components that cannot import dataplane (binance_collector, the bot venv, webapp, research) keep a
copy that `dataplane/tests/test_p9.py` checks. History lives permanently in Fabric SQL `axioma-research` (`market.*`, `trading.*`).

**The retention rule** (`p9.py`). A partition goes once it *ends* at or before `now - 47 h`: every row younger than
47 h is always there (the webapp's `QUESTDB_HORIZON_HOURS = 47`, the bot warm-ups up to 46 h (`RETENTION_H`; ax1h needs 34 h) and the research
loaders' 44 h Fabric switch (`AUTO_FABRIC_AGE`) rely on it), and no row is older than 48 h plus one backstop period. TTL does this on
every commit (U5); the backstop does it for tables that get no commits (at_* over a weekend, dp_gap, ct_* while
the market is closed).

**Backstop** `python -m dataplane.qdb_retention [--dry-run] [--tables ...] [--json]`, run every 10 minutes by
`deploy/dataplane-qdb-retention.timer`. Per table (default list `p9.RETENTION_TABLES`: bn_*, ct_depth, ct_spot,
at_*, dp_*; absent tables are skipped):

- X = `floor(now - 47 h)` to the table's partition unit; for HOUR partitions this selects the same partitions as
  `DROP PARTITION WHERE ts < dateadd('h', -48, now())` (QuestDB compares X with the partition *start*, U5; an aligned
  X never cuts a partition, so exactly the rows `ts < X` go). On DAY/MONTH tables (not recreated yet) it keeps more.
- Fabric coverage before anything is dropped: per hour of the partitions to drop, `count(Fabric) >= count(QuestDB)`
  (`p9.COVERAGE`: `market.<t>` for bn_* / ct_*, `trading.<t>` for at_*, nothing for the writer's dp_* metrics;
  `QDB_RETENTION_COVERAGE=table=schema.table|none,...` overrides). Coverage short, Fabric unreachable, WAL suspended
  or an unknown table: the table is **refused** (not touched), the others still run, exit 1 (unit "failed").
- `ALTER TABLE t DROP PARTITION WHERE ts < 'X'`, wait for the WAL apply, verify the oldest partition is at X or later,
  log partitions, rows and range. `--dry-run` runs every check and prints the statements.

`--set-ttl [--tables ...] [--dry-run]` moves live tables to the current horizon in place: `ALTER TABLE t SET TTL 47 HOURS`
(QuestDB 10.1, works on WAL tables) for every listed HOUR table whose TTL differs; idempotent, tables already at 47 HOURS,
non-HOUR tables and absent tables are left alone. Run once when the horizon changes; `--dry-run` only prints.

`--drop-table T` drops a retired table whole after a Fabric coverage check of its whole range (`--unit day` default for
ct_tick / ct_backfill_log): only `<t>_old`, `<t>_v2`, `<t>_p9new`, `bn_depth_update`, `bn_book_l2`, `ct_tick`,
`ct_backfill_log`; live tables are refused. For ct_* it holds the backfill cron's lock
(`/run/lock/axioma-ctrader-backfill.lock`) and refuses if the row count changes during the check.

**Recreate** `python -m dataplane.qdb_recreate --table T [--step copy|swap|all] [--dry-run]`. The partition unit cannot
be changed with ALTER, so the table is rebuilt from its own `SHOW CREATE TABLE` (same columns, types, symbol options and
DEDUP keys; only the PARTITION clause changes), keeping the hours the TTL keeps (from `floor_hour(now - 47 h)`):

- `copy` (writer may run; DEDUP tables only): `CREATE TABLE T_p9new (...) PARTITION BY HOUR TTL 47 HOURS WAL DEDUP ...`,
  then one `INSERT INTO T_p9new SELECT ... FROM T WHERE <one hour>` per hour.
- `swap` (writer stopped: `systemctl is-active dataplane-qdb-writer` must not say active; at_*: the tool holds the
  trade-warehouse cron's flock, the cron skips one 5-minute run): waits for T's WAL, compares hourly counts T vs T_p9new
  for every hour the TTL keeps, re-copies hours that changed since the copy (DEDUP absorbs the overlap), compares again
  (must be equal), then `RENAME TABLE T TO T_old; RENAME TABLE T_p9new TO T` (the first rename is undone if the second
  fails) and checks T is HOUR TTL 47 WAL.
- `all` = copy + swap with the writer stopped from the start (small tables, at_*, tables without DEDUP: dp_visibility,
  dp_writer_event).
- Rehearsal against a scratch QuestDB (never production): `QUESTDB_HTTP` (or `--questdb`) points every P9 tool at it,
  `--no-writer-check` skips the `systemctl is-active` check (the real writer keeps running), `--lock-file PATH`
  (at_*) holds that flock file instead of the trade-warehouse cron's, so a rehearsal cannot make production skip a run.
- Re-running a finished table prints "already ... nothing to do" (exit 0). The rows older than 47 h stay in `T_old`
  until `qdb_retention --drop-table T_old`.

The writer pause is safe because the bus retains every message (72 h) and the durable consumer resumes from its cursor;
collectors and the fabric-shipper are not touched. Code that (re)creates tables now creates the P9 shape:
`binance_collector/schema.py` (all bn_*), the writer's dp_* DDL, `trade_warehouse sync` (at_*).

**Other P9 changes.** `trade_warehouse sync` sends QuestDB only journal rows of the last 48 h (`--qdb-horizon-h`,
env `TW_QDB_HORIZON_H`, default `p9.QDB_RETENTION_HOURS`, 0 = all; otherwise an instance with no row in 47 h would re-send its whole journal every
5 minutes, since its high-water mark comes from QuestDB); the Fabric leg is unchanged. `trade_warehouse scorecard`
reads Fabric by default (env `TW_SCORECARD_SOURCE`); the P7a `scorecard-compare` gate is pre-P9 only. The cTrader
backfill resolves an unset `BACKFILL_QDB` to "on only while QuestDB has ct_tick" (the owner's cron line is unchanged
and stops writing QuestDB once ct_tick is dropped; `BACKFILL_QDB=1` would create it again). `tools.fabric_sink load`
never replaces a QuestDB slice with fewer rows than Fabric holds and skips tables that left QuestDB.

**Gate** `python -m dataplane.check_p9 [--days 7] [--slack-min 10] [--allow-retired] [--checks ...]`, exit 0/1/2:
`shape` (HOUR TTL 47 WAL), `age` (oldest partition starts < 48 h + slack ago), `retired` (ct_tick, ct_backfill_log,
legacy, `_v2`, `_old`, `_p9new` gone), `coverage` (hours still in QuestDB: Fabric has at least as many rows; continuous
streams bn_book_ticker / bn_agg_trade / bn_book_l5 / bn_mark_price: no empty Fabric hour before QuestDB's oldest hour
in the last `--days`), `readers` (bots on `questdb_*` need <= 47 h and QuestDB holds it for their symbol; kql bots are
unaffected; webapp horizon and research Fabric switch <= 47 h), `writers` (DDL in code is HOUR TTL 47; backfill
default off without ct_tick), `timer` (dataplane-qdb-retention.timer active).

## DEPLOY (P9)

Executed 2026-11-21 / 22 (every table is HOUR TTL 47, the backstop timer runs); the steps remain the procedure for
rebuilding a table and for the rollbacks below. Original prerequisites (section 10 gate): P1 verified, P4 (and P5 for ct_*) live >= 7 days with zero gaps, all of P7 merged; the
D10 freeze of the sealed confirmation's live window is done (`research/binance_wide/freeze_extract.py freeze` up to
the last complete hour, then `... verify`). The branch is merged on main; merging installs and starts nothing, but the
trade-warehouse cron runs the new sync code from its next tick (48 h horizon for the QuestDB leg, harmless before the
recreate). All commands as root from `/root/axioma-analytics`. The collectors must be bus-only (a collector writing
QuestDB directly could re-create a table by ILP during a swap):

```bash
grep -H '^SINK' /etc/binance-collector/*.env                      # every line SINK=bus
q() { curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=$1"; echo; }    # read helper used below
```

**1. Verify Fabric coverage (read-only; every command must pass)**

```bash
venv/bin/python -m dataplane.check_p4 --hours 72                              # bn_* hourly QuestDB = Fabric
venv/bin/python -m dataplane.check_p9 --checks coverage,readers,writers --allow-retired
venv/bin/python -m tools.fabric_sink verify --tables market.ct_tick,market.ct_backfill_log   # both OK, exit 0
venv/bin/python -m dataplane.qdb_retention --dry-run                          # backstop plan, every table covered
for t in bn_book_ticker_v2 bn_agg_trade_v2 bn_depth_snapshot_v2 bn_book_l5_v2 bn_mark_price_v2 bn_collector_event_v2 \
         bn_book_l2 bn_book_l2_v2 bn_depth_update bn_depth_update_v2 ct_tick ct_backfill_log; do
  venv/bin/python -m dataplane.qdb_retention --drop-table $t --dry-run; done     # every one "-> covered"
```

**2. Recreate the tables, one by one** (`--dry-run` first for any table you are unsure about)

(a) qdb-writer tables: copy while the writer runs, then ONE short writer stop for all swaps (about a minute per
table: WAL wait, two hourly count queries, the re-copy of the last hour, two renames). bn_book_ticker last: ax5m-bn
reads it, so do the stop while ax5m-bn is flat (a slot that closes during the stop is skipped as stale data).
bn_book_l5, ct_depth and ct_spot already have the P9 shape (the tool says "nothing to do").

```bash
W="bn_mark_price bn_collector_event bn_depth_snapshot bn_agg_trade dp_gap bn_book_ticker"
for t in $W; do venv/bin/python -m dataplane.qdb_recreate --table $t --step copy || break; done
sudo systemctl stop dataplane-qdb-writer
for t in $W; do venv/bin/python -m dataplane.qdb_recreate --table $t --step swap || break; done
for t in dp_visibility dp_writer_event; do venv/bin/python -m dataplane.qdb_recreate --table $t --step all || break; done
sudo systemctl start dataplane-qdb-writer                                    # ALWAYS, also after an abort
journalctl -u dataplane-qdb-writer -n 20 --no-pager | grep -E "tables ready|metrics"   # num_pending back to ~0
q "select table_name, partitionBy, ttlValue, ttlUnit from tables() order by table_name"
```

A swap that aborts renames nothing for that table (the message says why); tables swapped before it are done. Start
the writer, fix the cause, and in the next stop window run `--step swap` again for the rest (a leftover `T_p9new` is
re-used; `qdb_retention --drop-table T_p9new` discards it to start over).

(b) at_* (written by the 5-minute cron: the tool holds its flock, so nothing is stopped; the cron skips one tick):

```bash
for t in at_run at_signal at_order at_fill at_trade at_risk_event at_transition at_bar at_schema_version; do
  venv/bin/python -m dataplane.qdb_recreate --table $t --step all || break; done
```

**3. Enable the backstop**

```bash
sudo cp deploy/dataplane-qdb-retention.service deploy/dataplane-qdb-retention.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now dataplane-qdb-retention.timer
sudo systemctl start dataplane-qdb-retention; journalctl -u dataplane-qdb-retention -n 40 --no-pager
systemctl list-timers dataplane-qdb-retention.timer
```

**4. Drop `_old`, `*_v2` and the legacy tables** (after the new tables have run for a day; each drop re-checks Fabric
coverage of the whole table and refuses if Fabric is short; dp_*_old have no Fabric copy by design)

```bash
q "select table_name from tables() where table_name like '%_old' or table_name like '%_v2'"     # the list to drop
for t in bn_mark_price_old bn_collector_event_old bn_depth_snapshot_old bn_agg_trade_old dp_gap_old bn_book_ticker_old \
         dp_visibility_old dp_writer_event_old at_run_old at_signal_old at_order_old at_fill_old at_trade_old \
         at_risk_event_old at_transition_old at_bar_old at_schema_version_old \
         bn_book_ticker_v2 bn_agg_trade_v2 bn_depth_snapshot_v2 bn_book_l5_v2 bn_mark_price_v2 bn_collector_event_v2 \
         bn_book_l2 bn_book_l2_v2 bn_depth_update bn_depth_update_v2; do
  venv/bin/python -m dataplane.qdb_retention --drop-table $t || break; done     # "absent" for names that never existed
```

**5. Drop ct_tick and ct_backfill_log** (Fabric-only from now; the tool holds the backfill cron's lock, so it waits for a
running backfill)

```bash
venv/bin/python -m tools.fabric_sink verify --tables market.ct_tick,market.ct_backfill_log   # OK again, just before
venv/bin/python -m dataplane.qdb_retention --drop-table ct_tick
venv/bin/python -m dataplane.qdb_retention --drop-table ct_backfill_log
# the next 03:23 backfill (cron unchanged) logs: "BACKFILL_QDB unset: QuestDB ct_tick absent (P9), QuestDB target off"
grep -E "BACKFILL_QDB|targets:" /var/log/axioma/ctrader-backfill.log | tail -2                # targets: fabric
```

**6. Gate**

```bash
venv/bin/python -m dataplane.check_p9; echo exit=$?                          # 0 = PASS
```

Then section 10's last condition: bots fine for a week (ax5m-bn: no rise in `qdb_error` / skipped slots).

**Rollback**

- Backstop off: `sudo systemctl disable --now dataplane-qdb-retention.timer`.
- Stop the eviction of one table without a rebuild (HOUR partitions stay, data accumulates again from now on; the
  older history is in Fabric): `q "ALTER TABLE T SET TTL 0 HOURS"` (U5: works on WAL tables).
- Undo one swap while `T_old` still exists (writer stopped; at_*: right after a cron tick):

  ```bash
  sudo systemctl stop dataplane-qdb-writer
  q "RENAME TABLE 'T' TO 'T_p9bad'"
  q "RENAME TABLE 'T_old' TO 'T'"
  q "INSERT INTO T SELECT * FROM T_p9bad WHERE ts >= '2026-11-22T10:00:00.000000Z'"   # from the hour of the swap
  sudo systemctl start dataplane-qdb-writer
  venv/bin/python -m dataplane.qdb_retention --drop-table T_p9bad          # later, coverage-checked
  ```

  The columns are in the same order (the new table was built from SHOW CREATE TABLE). DEDUP tables absorb an overlap;
  for dp_visibility / dp_writer_event start the INSERT exactly at the swap time.
- at_* complete again from the journals: `venv/bin/python -m tools.trade_warehouse sync --qdb-horizon-h 0 --no-fabric`.
- ct_tick back in QuestDB: `BACKFILL_QDB=1 FROM=2025-12-11 tools/ctrader_backfill/run_all.sh` re-creates it and
  re-fetches from the cTrader API (hours; research reads Fabric `market.ct_tick` anyway).
- Code: revert the merge. The DDL changes only affect tables created afterwards; `TW_SCORECARD_SOURCE=questdb` and
  `TW_QDB_HORIZON_H=0` restore the old scorecard / sync behaviour.

## Tests

```bash
venv/bin/python -m pytest dataplane/tests binance_collector/tests -q      # offline, about 7 s
```
