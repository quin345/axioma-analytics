# dataplane: bus library and tools (phase P2)

Implements phase P2 of [`docs/DATA_PLATFORM.md`](../docs/DATA_PLATFORM.md): the NATS JetStream bus,
event envelope v1, JSON Schemas, publisher, consumer base class, row builders and tools. Phase P3
adds the Binance side: `binance_collector` publishes with `SINK=both|bus`, `qdb_writer.py` consumes into
QuestDB and `check_p3.py` is the gate checker (see [P3: Binance via the bus](#p3-binance-via-the-bus) and
[DEPLOY](#deploy-p3)). P5 moves the cTrader collector onto the bus (see [P5](#p5-ctrader-via-the-bus) and [DEPLOY (P5)](#deploy-p5)).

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
  qdb_writer.py   P3: durable consumers MD_BINANCE + OPS -> QuestDB (python -m dataplane.qdb_writer)
  check_p3.py     P3: gate checker bn_* vs bn_*_v2 (python -m dataplane.check_p3)
  es_forwarder.py P5: MD_CTRADER ctrader.depth -> Eventstream custom endpoint (python -m dataplane.es_forwarder)
  check_p5.py     P5: gate checker agg_dom (Kusto) vs ct_depth (python -m dataplane.check_p5)
  kql.py          read-only Kusto client for the P5 tools (settings from the repo .env)
  fabric_shipper.py  P4: durable consumers MD_BINANCE + OPS -> Fabric market.* (python -m dataplane.fabric_shipper)
  check_p4.py     P4: gate checker QuestDB bn_* vs Fabric market.* hourly (python -m dataplane.check_p4)
  p9.py           P9: retention rule, Fabric coverage check, QuestDB admin client (dry-run safe), table registry
  qdb_retention.py  P9: wall-clock backstop + Fabric-checked whole-table drops (python -m dataplane.qdb_retention)
  qdb_recreate.py P9: rebuild one table as PARTITION BY HOUR TTL 47 HOURS WAL (python -m dataplane.qdb_recreate)
  check_p9.py     P9: gate checker (python -m dataplane.check_p9)
  tools/          provision, status, soak, restart-test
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

The image is a scratch image (no shell): inspect with `docker logs nats`, `docker stats nats` and the
monitoring port. After P3 the collectors depend on it, so rollback becomes "set `SINK=questdb` and restart".

Limits (conf): `max_file_store` 200 GB (streams reserve 163 GB, MD_BINANCE 150 GB logical since 2026-11-21 for BTCUSDT; the rest is headroom for the temporary
4 GB `SOAK` stream), `max_memory_store` 128 MB (unused), `sync_interval` 10 s.

## Streams and consumers (section 3.1)

| Stream | Subjects | Limits | Consumers (durable, pull, explicit ack) |
|---|---|---|---|
| `MD_CTRADER` | `md.ctrader.>` | file, s2, 72 h, 10 GB, discard old, dup window 2 min | `qdb_writer` (ack_wait 30 s, max_ack_pending 20 k), `fabric_shipper` (600 s, 500 k), `es_forwarder` (60 s, 5 k, filter `md.ctrader.depth.>`) |
| `MD_BINANCE` | `md.binance.>` | same, 50 GB | `qdb_writer`, `fabric_shipper` |
| `OPS` | `ops.>` | 7 d, 1 GB | `qdb_writer` (filter `ops.*.collector_event.>`, P3), `fabric_shipper` |
| `TR` | `tr.>` | 7 d, 2 GB | `qdb_writer`, `fabric_shipper` |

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
- `ctrader.depth`: payload is exactly today's Event Hub body (so the es-forwarder re-sends it unchanged);
  `ts_exch` is the last spot timestamp, `ts_exch_src = "last_spot"`; `ts_recv` lives in the envelope.
  The es-forwarder adds the `ts_recv` column to `agg_dom` only once D5 is wired in the collector (P5).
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

### Design note: sync / Twisted wrapper for the cTrader collector (P5, other repo)

`collector/main.py` runs on the Twisted reactor and expects a sink with `send(record, partition_key)`,
`flush()`, `close()` that raises on failure (a raise makes the process exit 1 and systemd restart it).
Proposed `BusSink`:

1. One daemon thread runs an asyncio loop that owns a `Publisher`. The reactor thread never touches
   asyncio objects directly.
2. `send(record, key)`: in `on_depth`, take `recv_us = time.time_ns() // 1000` first (decision D5), build
   `adapters.ctrader_depth(row, timestamp_ms)` in the reactor thread (cheap, about 10 events/s), then
   `loop.call_soon_threadsafe(pub.publish_event, ev, recv_us)`. FIFO scheduling keeps pseq in reactor
   order. It never waits for the network.
3. `flush()` (called every 0.25 s by `LoopingCall`) is a non-blocking health check, not an I/O call: raise
   if the bus has been unreachable for more than N s (`pub.connected` false, e.g. 60 s) or if the
   `dropped` counter moved. That keeps today's "fatal on a failed send" behaviour without coupling the
   reactor to NATS latency, and matches section 3.6 (buffer, exit 1 after N s, systemd restarts).
4. `close()`: `asyncio.run_coroutine_threadsafe(pub.close(10), loop).result(12)`; raise if messages are left.
5. The partition key `<account>-<symbolId>` is already part of the subject, so ordering per stream is
   preserved by the single FIFO and the single publishing task.

Alternative for the P5 architect to weigh: install Twisted's `asyncioreactor` so the reactor runs on an
asyncio loop and the `Publisher` is used directly, without a thread. It removes the thread but changes the
reactor under the cTrader session code, which is the riskier change.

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
binance_collector  --SINK=both|bus-->  NATS MD_BINANCE (markets, book_l5, snapshots) + OPS (collector events)
                                          |  durable pull consumers `qdb_writer`
                                          v
                              dataplane.qdb_writer  -->  QuestDB bn_*<TABLE_SUFFIX>  (+ dp_gap, dp_visibility, dp_writer_event)
```

**Collector** (`binance_collector/outputs.py`): env `SINK` = `questdb` (default, today; no NATS import at all),
`both` (publish AND write QuestDB directly: the 48 h parallel run) or `bus`. `publish` only appends to a bounded
buffer (`BUS_BUFFER_MSGS` 300 k / `BUS_BUFFER_MB` 160; the oldest is dropped beyond it and shows downstream as a
`(run, pseq)` gap), so the websocket read loop never waits for NATS; a bus error is counted and never touches
the QuestDB path. `src` = `binance-collector@<SYM>`. Market data and events use two publishers (own `run`, own
`pseq`), so the sequence inside each stream is contiguous. Counters (`md_published`, `md_acked`, `md_buffered`,
`md_dropped`, `md_retried`, `ops_*`, `bus_errors`, `qdb_*`) are logged every 60 s as `sink stats` and at exit
(`stopped`). The publisher keeps up to `BUS_INFLIGHT_BATCHES` (4) batches of 1000 in flight: messages go on the wire strictly in
order, only the ack wait overlaps; after a failure no new batch starts, the in-flight ones settle and every failed message is
re-sent in pseq order (a late retry shows as `gap` then `late`, never a false loss). Both copies of a collector event carry the same `ts`. About 45 us of CPU per message (measured).

**Writer** (`python -m dataplane.qdb_writer`, unit `deploy/dataplane-qdb-writer.service`). Linger batching: the consumer
collects fetches for `QDB_LINGER_MS`, the sink sorts each table by `ts` and POSTs one request (one WAL commit) per table, and
only after every POST succeeded are the JetStream messages acked; a failure naks them all (replays are idempotent through the
dedup keys). Metrics: `commits.<table>` counters, `batches`, `write_ms_last`, `visible_ms_last` (now includes the linger).

| env | default | |
|---|---|---|
| `TABLE_SUFFIX` | empty (the unit sets `_v2`) | physical table = `TABLE_PREFIX` + `bn_x` + `TABLE_SUFFIX` |
| `TABLE_PREFIX` | empty | scratch tests (`zz_p3_`) |
| `NATS_URL`, `QUESTDB_HTTP` | `nats://127.0.0.1:4222`, `http://127.0.0.1:9000` | |
| `WRITER_CONSUMERS` | `MD_BINANCE:qdb_writer,OPS:qdb_writer` | `stream:durable` pairs |
| `WRITER_EXCLUDE_STREAMS` | empty | streams left out of `WRITER_CONSUMERS`; `MD_BINANCE` once the Rust writer (`rust/bn-qdb-writer`, unit `dataplane-bn-writer`) owns it |
| `GAP_GRACE_S` | 30 | a pseq hole is confirmed (logged, `dp_gap`) only if still open after this |
| `QDB_LINGER_MS` | 150 | fetches are collected for this long (from the first buffered message) and written as one ILP request per table, sorted by `ts`, then acked; 0 = write and ack per fetch (about 90 commits/s on BTC bursts) |
| `QDB_BATCH_ROWS` | 20000 | rows per ILP request; also the message cap that flushes early (at most 15 000, below the durable's `max_ack_pending` 20 000) |
| `PROBE_INTERVAL_S` | 2 | visibility probe (0 = off) |
| `QDB_SKIP` | empty | comma list of `<SYMBOL>:<table>` (e.g. `BTCUSDT:bn_agg_trade`; the retired `bn_depth_update` / `bn_book_l2` are still accepted and ignored): those rows are not written, the message is still acked (counted as `skipped_rows`) |

- Creates its tables at start (`CREATE TABLE IF NOT EXISTS`, the DDL of `binance_collector/schema.py`; the shadow
  tables only differ by name). `bn_collector_event` is created WITH `DEDUP UPSERT KEYS(ts, symbol, kind)` (the
  collector's own table has no keys; the bus is at-least-once).
- A batch is acked only after QuestDB answered 2xx. Any failure raises, the consumer naks, the batch returns;
  the tables' DEDUP keys make that safe. A 4xx (QuestDB refuses a row) is bisected down to the offending rows,
  which are logged and counted (`bad_rows`); everything else is written.
- `dp_gap (ts, src, run, from_pseq, to_pseq)`: pseq ranges missing for longer than `GAP_GRACE_S`. A late arrival
  inside the grace period (publisher retry) is not a loss. A gap that spans a writer restart is not seen (the
  tracker is in memory); the consumer cursor itself loses nothing.
- Visibility: every `PROBE_INTERVAL_S` the writer polls QuestDB (10 ms) for the last `bn_book_ticker` row it wrote
  and stores `now - recv_ts` in `dp_visibility (ts, target, recv_ts, latency_us)`: real "row is queryable"
  latency, including bus, consumer batch and WAL apply. Samples taken while the writer catches up after a
  restart carry the backlog age and are in the data (a few samples among tens of thousands).
- Lag metrics: a `metrics {...}` log line every 10 s: per stream `fetched`, `processed`, `gaps`, `num_pending`,
  `lag_ms_last`, `recv_lag_ms_last`, `ack_floor_age_s`, `open_gaps`; sink `rows`, `batches`, `write_ms_last`,
  `ilp_lag_ms_last`, `visible_ms_last`, `visible_ms_p50_p99`, `bad_rows`, `write_errors`.
- `OPS/qdb_writer` has the consumer filter `ops.*.collector_event.>` (`provision` updates it in place):
  otherwise it would receive `ops.reject.*` and re-reject its own rejects.

**Gate checker** (`python -m dataplane.check_p3 --hours 48 [--since ISO] [--suffix _v2] [--require-restarts]`),
exit 0 = pass, 1 = a check failed, 2 = could not run:

- `counts`: per table, per minute, `count(bn_x) == count(bn_x_v2)`;
- `keys`: the dedup key sets are equal (`bn_collector_event`: `ts, symbol, kind, detail`), by SQL `EXCEPT` in
  both directions, `--chunk-min` (60) minutes per query;
- `visibility`: p50/p99 of `dp_visibility` in the window, p99 < 500 ms (`--p99-ms`), at least `--min-samples`;
- `gaps`: no `dp_gap` row in the window;
- `restarts`: collector and writer starts in the window (the gate needs one of each; `--require-restarts` makes it
  a failure when there is none).

`--skip SYMBOL:table,...` (default: env `QDB_SKIP`) leaves those symbol/table pairs out of `counts` and `keys` on
both sides (`AND symbol NOT IN (...)`), other symbols of the same table are still compared; `--skip-tables` drops
a whole table. Run the gate with the same value as the writer and the collector.

**Market-data shape since 2026-11-21 (owner decision, all symbols incl. XAUUSDT): top 5 book levels + trades.**
`bn_depth_update` is no longer emitted (not to QuestDB, not to the bus), `bn_book_l2` is replaced by `bn_book_l5`
(5 levels, a row only when the top 5 changed; created `PARTITION BY HOUR TTL 47 HOURS`), `bn_depth_snapshot` keeps the
top 5 levels per side. The earlier BTCUSDT-only skip (`QDB_SKIP_TABLES=bn_depth_update`, `QDB_SKIP=BTCUSDT:bn_depth_update`)
is obsolete and can be removed from the env files. Old `bn_depth_update` / `bn_book_l2` (and `_v2`) tables are not
dropped; they age out (or are dropped by hand). `check_p3` no longer lists them; it compares only tables present on
both sides, so start the window at the switch (`--since`; `bn_book_l5` before that is absent on both sides and left out).

The window is `[end - hours, end)`, `end = now - 120 s` rounded to the minute. Rows before the SINK=both restart
are not in the shadow tables, so use `--since` = that restart (rounded up to a minute) when the run is shorter
than the window.

## DEPLOY (P3)

Prerequisites: the branch is merged on main; NATS runs (`docker ps | grep nats`); all commands from
`/root/axioma-analytics`. The collectors keep running the old code until they are restarted in step (b).

**(a) Install and start the writer (shadow tables, no collector touched)**

```bash
sudo cp deploy/dataplane-qdb-writer.service deploy/binance-collector@.service /etc/systemd/system/
sudo systemctl daemon-reload
venv/bin/python -m dataplane provision          # OPS/qdb_writer gets its filter; everything else "unchanged"
sudo systemctl enable --now dataplane-qdb-writer   # TABLE_SUFFIX=_v2 comes from the unit
journalctl -u dataplane-qdb-writer -n 20 --no-pager   # "tables ready", "starting: suffix='_v2'"
curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select table_name from tables() where table_name like '%_v2' or table_name like 'dp_%'"
```

**(b) Parallel run, one symbol at a time** (XAUUSDT, then XAGUSDT, PAXGUSDT, XAUTUSDT; wait for the checks
below before the next one). The restart re-snapshots the book: a `disconnect`/`connect`/`snapshot` sequence in
`bn_collector_event` and extra `bn_depth_snapshot` rows are expected.

```bash
f=/etc/binance-collector/XAUUSDT.env
sudo sed -i '/^SINK=/d' $f && echo 'SINK=both' | sudo tee -a $f
sudo systemctl restart binance-collector@XAUUSDT
journalctl -u binance-collector@XAUUSDT -n 30 --no-pager       # "starting ... sink=both", "sink stats" with md_acked rising
journalctl -u dataplane-qdb-writer -n 3 --no-pager | grep metrics   # processed rising, num_pending ~ 0, visible_ms_p50_p99
curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select symbol, count() from bn_book_ticker_v2 group by symbol"
```

During the 48 h do the gate's restart tests once each, in the window: `sudo systemctl restart
binance-collector@XAUUSDT` and `sudo systemctl restart dataplane-qdb-writer` (graceful stops drain both paths;
a SIGKILL or crash of a collector loses a different tail on each path, so one minute may differ: note it and
exclude that minute by starting the next window after it).

**(c) Gate, 48 h after the last SINK=both restart**

```bash
venv/bin/python -m dataplane.check_p3 --hours 48 --require-restarts      # or: --since 2026-11-23T09:00:00Z
echo exit=$?                                                              # 0 = gate passed
```

Gate (section 10): per-minute counts equal, key sets equal, visibility p99 < 500 ms, no confirmed gap, a collector
restart and a writer restart inside the window and still equal.

**(d) Cutover: collectors bus-only, the writer writes bn_\***

```bash
# 1. the keyless event table gets the dedup keys the writer's copy already has
curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=ALTER TABLE bn_collector_event DEDUP ENABLE UPSERT KEYS(ts, symbol, kind)"
# 2. the writer targets bn_* (replays of the rows the collectors still write directly are absorbed by DEDUP)
sudo mkdir -p /etc/dataplane && echo 'TABLE_SUFFIX=' | sudo tee /etc/dataplane/qdb-writer.env
sudo systemctl restart dataplane-qdb-writer
# 3. one symbol at a time: the collector goes bus-only
f=/etc/binance-collector/XAUUSDT.env
sudo sed -i '/^SINK=/d' $f && echo 'SINK=bus' | sudo tee -a $f
sudo systemctl restart binance-collector@XAUUSDT
# 4. verify, then (after a day, nothing depends on them) drop the shadow tables
venv/bin/python -m dataplane.check_p3 --suffix "" --hours 1 --checks visibility,gaps
for t in bn_book_ticker bn_agg_trade bn_depth_snapshot bn_book_l5 bn_mark_price bn_collector_event; do
  curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=DROP TABLE ${t}_v2"; done
```

**(e) Rollback (one line per symbol; works in both phases)**

```bash
sudo sed -i 's/^SINK=.*/SINK=questdb/' /etc/binance-collector/XAUUSDT.env && sudo systemctl restart binance-collector@XAUUSDT
```

The collector then writes QuestDB directly exactly as before the change (and does not import NATS). Afterwards
stop the writer (`sudo systemctl disable --now dataplane-qdb-writer`); after the cutover a still-running writer
would only rewrite identical rows (DEDUP) but is no longer needed for rollback. Remove the shadow tables as in
(d) 4 if they exist. The streams keep the messages for 72 h; nothing else depends on them yet.

Scratch integration test used for the gate logic (no production stream or table): a throw-away stream with
`zz.p3.>` subjects, the writer with `TABLE_PREFIX=zz_p3_ WRITER_CONSUMERS=ZZ_P3:zz_p3_writer`, `check_p3 --prefix
zz_p3_ --suffix _v2 --v1-prefix zz_p3_ --v1-suffix _v1`.

## P4: the Fabric shipper

`fabric_shipper.py` (`python -m dataplane.fabric_shipper`) is a durable consumer `fabric_shipper` on MD_BINANCE and
OPS (`SHIP_STREAMS`; MD_CTRADER joins at P5, TR at P7a). Every `SHIP_INTERVAL_S` (60, D2) or `SHIP_MAX_MSGS`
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

Bridge with the P1 dump: the durable is `deliver_policy=all` and the bus retains 72 h (MD_BINANCE from
2026-11-21 08:11 UTC, before the dump cutoff of 13:00), so the first start replays everything retained, overlapping the
dump (absorbed by the PKs). `--backfill-from 2026-11-21T13:00:00Z` (or `SHIP_BACKFILL_FROM`) makes the shipper exit 3 if
a fresh consumer's stream no longer reaches back that far; then run `python -m tools.fabric_sink load` once more first.

Gate checker: `python -m dataplane.check_p4 --hours 72 [--suffix ""] [--since ISO]` compares hourly counts of QuestDB
`bn_*<suffix>` and Fabric `market.*` over [now - hours, now - SHIP_INTERVAL_S - margin) and prints `meta.ship_offset`.
`--since` is the forced-stop test: it also compares per minute from that time on and requires MD_BINANCE `last_ts`
within `--lag-s` of the window end. Exit 0 pass, 1 mismatch, 2 failed to run.

## DEPLOY (P4)

Prerequisites: branch merged on main; NATS runs; `venv/bin/python -m dataplane provision` shows `fabric_shipper`
consumers (they exist since P2). All commands from `/root/axioma-analytics`. Nothing is installed or started by merging.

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

# rollback: stop the service; the bus keeps 72 h and Fabric keeps what was shipped
sudo systemctl disable --now dataplane-fabric-shipper
```

Bad data in a batch (a permanent Fabric error) blocks that stream: the shipper keeps naking and logging
`fabric copy of <table> failed`, because acking would lose data silently. Fix the cause (usually a column that is too
narrow: `ALTER TABLE ... ALTER COLUMN`) and the next redelivery succeeds. Alert on `ship_lag_s_last` > 900 and on `copy_errors`.

## P5: cTrader via the bus

```
ctrader-collector@  --SINK=both|bus-->  NATS MD_CTRADER  md.ctrader.depth.<broker>.<account>.<symbolId>  (ctrader.depth)
                                                         md.ctrader.spot.<broker>.<account>.<symbolId>   (ctrader.spot, D6)
      | SINK=eventhub|both: Event Hub directly (as before)         | durable consumers
      v                                                            v
  Eventstream dom_stream -> agg_dom      qdb_writer -> QuestDB ct_depth / ct_spot (HOUR, TTL 47 HOURS, DEDUP)
                        ^                fabric_shipper (SHIP_STREAMS incl. MD_CTRADER) -> market.ct_depth / ct_spot
                        +-- es_forwarder (SINK=bus only) -- same JSON body, same partition key
```

**Collector** (`/root/data-mining-project`, branch `feat/bus-sink`, `collector/bus_sink.py`). Env `SINK` in
`/etc/ctrader-collector/<instance>.env`:

| SINK | Event Hub | bus | failure semantics |
|---|---|---|---|
| `eventhub` (default) | exactly as before (no bus code imported, body unchanged) | - | as before |
| `both` | unchanged, plus the appended `ts_recv` field (D5) | depth + spot | a bus problem is logged (rate-limited), never fatal, never touches Event Hub |
| `bus` | - (the es-forwarder sends) | depth + spot | bus errors are fatal; a NATS outage only buffers (`BUS_FATAL_SECONDS`, default 0 = never fatal) |

- Bridge: one daemon thread runs an asyncio loop with two `Publisher`s (depth, spot: separate `run`/`pseq`, `src`
  `ctrader-collector@<instance>` and `.../spot`). The reactor thread builds the event and appends it to a bounded
  hand-off deque (20 000) and wakes the loop with `call_soon_threadsafe` only if no wake-up is pending; nothing on
  the reactor side can block. `flush()` (every 0.25 s) is a health check; `close()` drains (10 s) and makes the exit
  code 1 if anything was left (SINK=bus). Buffer `BUS_BUFFER_MSGS` 100 000 / `BUS_BUFFER_MB` 48 (the unit has
  `MemoryMax=256M`). A `bus stats` log line every 60 s (`depth_published`, `depth_acked`, `depth_buffered`, ...).
- `ts_recv` (D5): `time.time_ns()//1000` taken first in `on_depth` / `on_spot`. Envelope: integer us. Event Hub body
  (SINK=both): ISO-8601 with microseconds, appended as the last field. agg_dom has no `ts_recv` column (it has no
  `valid` column either, which the collector has always sent): Kusto drops the field, verified against
  `.show table agg_dom cslschema` (Eventstream processed ingestion, no ingestion mapping). Adding the column is a
  separate Kusto change (not done).
- Payload = the Event Hub body verbatim: same keys in the same order, the levels keep cTrader's raw integers
  (`adapters.ctrader_depth` no longer converts them to float), so `json.dumps(payload)` is byte-identical to the
  collector's body (tested end to end). Prices stay raw x 1e5 in `ct_depth` (as `webapp/depth_source.py` expects).
- Spot: one message per `ProtoOASpotEvent` with a timestamp; `bid`/`ask` null when cTrader omitted them (unchanged
  side); `seq` per stream starts at wall-clock us (unique across restarts, like `eventSeq`).
- The collector imports `dataplane` from `DATAPLANE_ROOT` (default `/root/axioma-analytics`): main must contain this
  branch before a collector runs SINK=both.

**qdb-writer**: default `WRITER_CONSUMERS` now includes `MD_CTRADER:qdb_writer`; creates `ct_depth` / `ct_spot`
(`rows.questdb.DDL`: `PARTITION BY HOUR TTL 47 HOURS WAL DEDUP UPSERT KEYS(ts, account, symbol_id, event_seq | seq)`).
`TABLE_SUFFIX` (the P3 `_v2`) never applies to the ct tables (`TABLE_PREFIX` does). Visibility probe on `ct_depth`
too (own probe slot, `dp_visibility.target = 'ct_depth'`).

**Fabric**: `rows.arrow.SPECS` `ct_depth` PK is `(account, symbol_id, ts, event_seq)`. Section 3.2 said
`(account, symbol_id, event_seq)`, but agg_dom history before the 2026-11-20 collector fix reused `eventSeq` after
every restart (acgmarkets 136: 465 756 reused values; icmarkets 114: 741 176), so IGNORE_DUP_KEY would have dropped
real events. ts matches the QuestDB dedup keys. The fabric-shipper builds the DDL from this spec; the history loader
uses the shipper's DDL.

**es-forwarder** (`python -m dataplane.es_forwarder`, unit `deploy/dataplane-es-forwarder.service`, env file
`/etc/dataplane/es-forwarder.env`, 0600): durable `MD_CTRADER/es_forwarder` (filter `md.ctrader.depth.>`), linger
`ES_LINGER_MS` 100, per partition key one `send_batch` per round (split when full), ack only after every send
returned, nak (backoff) otherwise; ids confirmed by Event Hub are remembered (LRU 200 k) so a half-failed batch does
not re-send its first half. Messages are forwarded whatever their timestamps (shape check only). **`ES_FROM_SEQ` is
mandatory**: the durable accumulates everything published during SINK=both, which the collectors already sent to
Event Hub; messages below it are acked without sending. Exit 2 (no restart loop) without it.

**Gate checker** `python -m dataplane.check_p5 [--hours 20] [--since ISO] [--streams 48664595-41,...]

Streams with no agg_dom rows in the window (bus-only collectors: the 48449283 account since 2026-11-22, `SINK=bus`) are listed as `no reference` with their ct_depth row count and are not compared; a stream that has agg_dom rows but no ct_depth rows still fails. If no stream of the window has a reference, the result is FAIL (`reference`).
[--baseline-since ISO --baseline-until ISO]`, exit 0 pass / 1 fail / 2 could not run:
`counts` (per stream and minute, distinct agg_dom eventIds == ct_depth rows; Kusto duplicates are reported),
`keys` (eventSeq sets per stream, hourly chunks), `lag` (agg_dom `ingestion_time() - timestamp` p50/p90/p99 per
stream; with a baseline window the gate is p50 increase of at most 50 ms; informational: `ingestion_time() - ts_recv`
joined on eventSeq). ct_depth keeps 47 h, so the start is clipped to its oldest row: run it at least every 44 h to
cover the 48 h gate. Measured 2026-11-21 without any change: p50 per stream varies by up to +99 ms between two
windows (acgmarkets), so compare windows of similar market activity and read the lag result with that noise in mind.

**History loader** `python -m tools.fabric_sink.ct_depth_history` (Kusto agg_dom to market.ct_depth): one Kusto
query and one Arrow bulk copy per UTC hour, no deletes (IGNORE_DUP_KEY), per-day verification per stream (distinct
`(eventSeq, timestamp)` in agg_dom == rows in Fabric) into `meta.load_log` (`source = 'kusto.agg_dom'`). Rows with a
null / pre-2015 timestamp are skipped and counted. About 145 s per 665 k-row day. Smoke 2026-11-21: day 2026-11-20,
664 501 rows, all three streams equal, table mirrored (`is_replicated = 1`).

## DEPLOY (P5)

Prerequisites: `feat/ctrader-via-bus` merged into axioma-analytics `main`, `feat/bus-sink` merged into
`/root/data-mining-project` `main` (both run from the main checkouts); NATS up; `python -m dataplane provision`
reports MD_CTRADER and its three consumers `unchanged`. Do the collector restarts while FX/gold is closed; BTCUSD
trades at weekends, so each BTCUSD restart loses the events of its reconnect (about 10-20 s, as any restart).

**(a) qdb-writer with the ct types** (no collector touched; MD_CTRADER is still empty)

```bash
cd /root/axioma-analytics
venv/bin/python -m dataplane provision
sudo systemctl restart dataplane-qdb-writer
journalctl -u dataplane-qdb-writer -n 30 --no-pager | grep -E "tables ready|starting"   # ct_depth, ct_spot; MD_CTRADER in consumers
curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select table_name, partitionBy, ttlValue, ttlUnit, dedup from tables() where table_name in ('ct_depth','ct_spot')"
```

**(b) collectors SINK=both** (Event Hub path unchanged + bus). BTCUSD first (it has data at weekends), then XAUUSD.

```bash
i=icmarketssc-48664595-BTCUSD; f=/etc/ctrader-collector/$i.env
sudo sed -i '/^SINK=/d' $f && echo 'SINK=both' | sudo tee -a $f >/dev/null
sudo systemctl restart ctrader-collector@$i
journalctl -u ctrader-collector@$i -n 20 --no-pager           # "starting ... sink=both"; after 60 s "bus stats" with depth_acked rising
venv/bin/python -m dataplane status                            # MD_CTRADER msgs rising; qdb_writer pending ~0; es_forwarder pending grows (expected)
curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select account, symbol_id, count(), max(ts), max(ts_recv) from ct_depth"
venv/bin/python -m dataplane.check_p5 --hours 1 --checks counts,keys   # after 10 min; start the window after the restart (--since)
# then the same for i=icmarketssc-48664595-XAUUSD
```

Note the restart time T_both. Optional, any time: the history copy up to the day of T_both (exclusive), then the day
of T_both itself once the fabric-shipper has shipped it from the bus (so the bus rows, which carry ts_recv, win):

```bash
nohup nice -n 10 venv/bin/python -m tools.fabric_sink.ct_depth_history --since 2026-11-05 --until <day of T_both> > /root/axioma-analytics/ct_depth_history.log 2>&1 &
# later: --since <day of T_both> --days 1
```

The fabric-shipper ships the ct tables once `SHIP_STREAMS` includes `MD_CTRADER` (P4 unit env), which must happen
within the 72 h retention of the first SINK=both message.

**(c) Gate, 48 h of SINK=both** (the market must be open: Sunday 22:00 UTC onwards for XAUUSD). At least every 44 h:

```bash
venv/bin/python -m dataplane.check_p5 --since <T_both + 1 min, or the end of the previous run> --hours 20; echo exit=$?
```

Pass = every run `counts` and `keys` OK for every stream across the 48 h, plus a collector restart and a writer
restart inside a compared window (`sudo systemctl restart ctrader-collector@...` / `dataplane-qdb-writer`; a graceful
stop drains both paths).

**(d) Cutover: es-forwarder on, collectors SINK=bus** (do it in one sitting, market closed if possible)

```bash
cd /root/axioma-analytics
# 1. forwarder env: the collector's Event Hub settings (nothing printed) + the cutover sequence later
sudo install -m 600 /dev/null /etc/dataplane/es-forwarder.env
sudo sh -c "grep -E '^(eventhub_namespace|eventhub_endpoint|AZURE_TENANT_ID|AZURE_CLIENT_ID|AZURE_CLIENT_SECRET)=' /etc/ctrader-collector/icmarketssc-48664595-XAUUSD.env >> /etc/dataplane/es-forwarder.env"
sudo cp deploy/dataplane-es-forwarder.service deploy/ctrader-collector@.service /etc/systemd/system/ && sudo systemctl daemon-reload
# 2. stop the collectors (SIGTERM flushes Event Hub and the bus)
sudo systemctl stop ctrader-collector@icmarketssc-48664595-BTCUSD ctrader-collector@icmarketssc-48664595-XAUUSD
# 3. everything up to here is already in agg_dom: forward only what comes after
seq=$(venv/bin/python -m dataplane.es_forwarder --cutover-seq)
echo "ES_FROM_SEQ=$seq" | sudo tee -a /etc/dataplane/es-forwarder.env >/dev/null
sudo systemctl enable --now dataplane-es-forwarder
journalctl -u dataplane-es-forwarder -n 20 --no-pager           # "starting: MD_CTRADER/es_forwarder -> event hub ..., from_seq=<seq>"
# 4. collectors bus-only
for i in icmarketssc-48664595-BTCUSD icmarketssc-48664595-XAUUSD; do
  sudo sed -i 's/^SINK=.*/SINK=bus/' /etc/ctrader-collector/$i.env && sudo systemctl start ctrader-collector@$i; done
# 5. verify: forwarder metrics (every 30 s) events rising, skipped_before_cutover = the SINK=both backlog;
#    es_forwarder pending ~0 in python -m dataplane status; agg_dom receives rows:
venv/bin/python -m dataplane.check_p5 --since <cutover + 1 min> --hours 1 --baseline-since <a SINK=both window start> --baseline-until <its end>
```

**Rollback** (any phase; restart while the market is closed if possible)

- From (b): set `SINK=eventhub` in `/etc/ctrader-collector/<i>.env` (same `sed` as above) and
  `sudo systemctl restart ctrader-collector@<i>`. The collector is exactly the old one (no bus import, body without
  ts_recv). ct_depth rows age out (TTL); nothing else depends on them.
- From (d): never run the forwarder and a SINK=both/eventhub collector at the same time (agg_dom would get every
  event twice). (1) `sudo systemctl stop ctrader-collector@...` (both instances); (2) wait until
  `python -m dataplane status` shows `es_forwarder pending=0 ack_pending=0` (the bus tail reaches agg_dom);
  (3) `sudo systemctl disable --now dataplane-es-forwarder`; (4) `SINK=eventhub` (or `both`) in the env files and
  `sudo systemctl start ctrader-collector@...`. To re-enable the forwarder later, repeat (d) with a new ES_FROM_SEQ.
- qdb-writer: `WRITER_CONSUMERS=MD_BINANCE:qdb_writer,OPS:qdb_writer` in `/etc/dataplane/qdb-writer.env` and a
  restart stops the ct tables (the stream keeps the messages 72 h).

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

Prerequisites (section 10 gate): P1 verified, P4 (and P5 for ct_*) live >= 7 days with zero gaps, all of P7 merged; the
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
