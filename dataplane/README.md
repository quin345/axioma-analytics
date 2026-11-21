# dataplane: bus library and tools (phase P2)

Implements phase P2 of [`docs/DATA_PLATFORM.md`](../docs/DATA_PLATFORM.md): the NATS JetStream bus,
event envelope v1, JSON Schemas, publisher, consumer base class, row builders and tools. **No
service uses it yet.** Collectors move to it in P3 (Binance) and P5 (cTrader).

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

Limits (conf): `max_file_store` 80 GB (streams reserve 63 GB; the rest is headroom for the temporary
4 GB `SOAK` stream), `max_memory_store` 128 MB (unused), `sync_interval` 10 s.

## Streams and consumers (section 3.1)

| Stream | Subjects | Limits | Consumers (durable, pull, explicit ack) |
|---|---|---|---|
| `MD_CTRADER` | `md.ctrader.>` | file, s2, 72 h, 10 GB, discard old, dup window 2 min | `qdb_writer` (ack_wait 30 s, max_ack_pending 20 k), `fabric_shipper` (600 s, 500 k), `es_forwarder` (60 s, 5 k, filter `md.ctrader.depth.>`) |
| `MD_BINANCE` | `md.binance.>` | same, 50 GB | `qdb_writer`, `fabric_shipper` |
| `OPS` | `ops.>` | 7 d, 1 GB | `qdb_writer`, `fabric_shipper` |
| `TR` | `tr.>` | 7 d, 2 GB | `qdb_writer`, `fabric_shipper` |

`provision` creates what is missing and updates what differs. It never deletes anything.

## Event types

| type | stream | key | row tables (QuestDB) |
|---|---|---|---|
| `binance.book_ticker` | MD_BINANCE | `<SYMBOL>:<u>` | `bn_book_ticker` |
| `binance.depth_update` | MD_BINANCE | `<SYMBOL>:<u>` | `bn_depth_update` (one row per level) |
| `binance.agg_trade` | MD_BINANCE | `<SYMBOL>:<a>` | `bn_agg_trade` |
| `binance.mark_price` | MD_BINANCE | `<SYMBOL>:<E>` | `bn_mark_price` |
| `binance.depth_snapshot` | MD_BINANCE | `<SYMBOL>:<lastUpdateId>:<ts_recv>` | `bn_depth_snapshot` (one row per level) |
| `binance.collector_event` | OPS | `<symbol>:<kind>:<ts_recv>` | `bn_collector_event` (`ops_collector_event` after P9) |
| `ctrader.depth` | MD_CTRADER | `<account>-<symbolId>-<eventSeq>` (= `eventId`) | `ct_depth` |
| `ctrader.spot` | MD_CTRADER | `<account>-<symbolId>-<ts_exch_ms>-<seq>` | `ct_spot` |

Row builders are pure: `rows.qdb_rows(env)` gives rows byte-identical to what `binance_collector`
writes today (tests compare against `binance_collector.parse` and `binance_collector.sink`).
`rows.arrow.to_arrow(table, rows)` gives the Fabric column layout. `names=` maps to shadow tables
(`bn_*_v2` in P3). `rows.questdb.DDL` has the new `ct_depth` / `ct_spot` tables (not executed in P2).

Decisions made where the doc is silent (all additive, none contradicts it):

- `binance.mark_price`: `ts_exch = ts_event = E`. Binance `T` is the next funding time, so it is carried
  as payload `next_funding_ts`; today's row `ts` is `E`.
- `binance.book_ticker` / `agg_trade` / `depth_update`: `ts_exch = T`, `ts_event = E`, as in `parse.py`.
- `ctrader.depth`: payload is exactly today's Event Hub body (so the es-forwarder re-sends it unchanged);
  `ts_exch` is the last spot timestamp, `ts_exch_src = "last_spot"`; `ts_recv` lives in the envelope.
  The es-forwarder adds the `ts_recv` column to `agg_dom` only once D5 is wired in the collector (P5).
- `ctrader.spot` has no natural sequence, so the collector keeps a per-stream counter `seq`.
- `binance.book_l2` is not a bus type: it is derived from `depth_update` by the collector's book. P3
  decides whether the qdb-writer or the collector derives it.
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

## Tests

```bash
venv/bin/python -m pytest dataplane/tests -q      # offline, about 6 s
```
