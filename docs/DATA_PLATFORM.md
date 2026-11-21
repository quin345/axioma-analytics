# Data platform: target architecture

Status: **design approved by the owner on 2026-11-21 (D1–D10, §11)**. Written 2026-11-21 (branch
`docs/data-platform-design`). **P2 (bus + library) is built, soak-tested and deployed (idle `nats` container);
P3 (Binance via bus) is built on branch `feat/binance-via-bus`, awaiting deploy.** Everything else is still design. The current state
is in [SYSTEM_MAP.md](SYSTEM_MAP.md).

## 0. Summary

1. **The single write is a local durable log on the host: NATS JetStream** (one container,
   127.0.0.1 only, file storage). Every collector publishes each source message once, as a versioned
   envelope. Three independent consumers fan it out:
   **`qdb-writer`** (hot, local, sub-second) → QuestDB;
   **`fabric-shipper`** (micro-batches every 1–5 min, Arrow bulk copy) → Fabric SQL `axioma-research`;
   **`es-forwarder`** (cTrader only, at first) → the existing Eventstream `dom_stream` → Eventhouse
   `dom_ctrader.agg_dom`, which keeps working without changes.
2. **Live trading never waits on the WAN.** Today's cTrader path to Kusto lags 0.76–0.93 s at p50,
   2.3 s at p99 and up to 38 s at worst (measured). The local path lags about 0.12 s at p50 (measured
   for Binance → QuestDB today). A Fabric or WAN outage only delays the Fabric copy. JetStream buffers
   it on local disk for up to about 3 days.
3. **Fabric SQL `axioma-research` is the permanent research store** for every stream (`market.*`,
   `trading.*`, `bars.*`, `ops.*`). Writes are idempotent: a clustered primary key on the natural key
   `WITH (IGNORE_DUP_KEY = ON)` silently drops replays (verified). Eventstream has no SQL-database
   destination as far as I know (§3.2, to verify), so the shipper writes directly. Measured
   throughput is 50–60 k rows/s against roughly 1 k rows/s average needed.
4. **QuestDB keeps at most 24 h.** Tables are recreated `PARTITION BY HOUR TTL 23 HOURS`, so the age of
   the oldest data is always below 24 h, plus a wall-clock drop-partition backstop. `ct_tick` leaves
   QuestDB and becomes Fabric-only. This is **the last phase**. It runs only after the Fabric copy of
   history is verified, the fan-out has been live for at least 7 days without gaps, and every reader
   of data older than 24 h has been repointed.
5. **Bots move to QuestDB for slot closes.** They read raw `ct_depth` rows and bucket them with the
   bot's own `reference_rows()`, which has the same semantics as the KQL query by construction. KQL
   stays the fallback, and stays the warm-up source for windows longer than 24 h (ax1h needs 34 h,
   ax30m 22 h). The gain is that `data.grace_s` drops from 2–3 s to about 0.5–1 s. Entry delay is a
   measured cost (−0.42 bp/trade on ax1m).
6. **Event envelope v1** (§5) carries a dedup `key`, the producer run and sequence (for gap
   detection), and **three clocks on every event**: `ts_exch`, `ts_event` and `ts_recv`. The cTrader
   collector gains `ts_recv`, an owner decision already open.
7. **Eventhouse `dom_ctrader` stays** during the migration as the real-time KQL layer: webapp
   terminal, bot warm-up and fallback. Whether to retire it is an explicit later decision (D4).
8. **Migration: 10 phases** (§10), each one worker on one branch, each with a gate and a rollback.
   The bus makes every cut-over replayable.

## 1. Measured facts (2026-11-21, this host)

| What | Value | How |
|---|---|---|
| cTrader `agg_dom` ingest lag (`ingestion_time() − timestamp`, last 24 h) | p50 757 / 790 / 925 ms, p90 1.1–1.4 s, p99 2.27–2.43 s, p99.9 3.7–4.0 s, max 34–38 s (BTCUSD / XAUUSD icm / XAUUSD acg) | Kusto query |
| cTrader event rate | 147 / 158 / 265 events/min per stream (about 10/s total), peak 339/min; about 0.4–0.75 KB per row incl. levels | Kusto |
| `agg_dom` contents | 5.84 M rows; icmarketssc 41 and 10026 only since 2026-11-20 05:29; acgmarkets since 2026-11-05; old `icmarkets/114` until 2026-11-15; **1 379 acgmarkets rows with a null or 1970 timestamp**; no update policies, no mappings (Eventstream writes `agg_dom` directly) | `.show tables details`, `.show table * policy update` |
| `dom_stream_raw` (legacy bronze) | 10.1 M rows, ingested 2026-10-18 → 2026-11-05, no longer written | Kusto |
| Kusto retention / caching | soft delete 365 000 d, hot cache 36 500 d (effectively forever) | `.show tables details` |
| Binance → QuestDB visibility lag (`now() − max(recv_ts)`) | p50 ≈ 120 ms, range 47–347 ms (flush 0.25 s + WAL apply), measured while QuestDB was at 536 % CPU from the history dump | 15 polls |
| Binance row rates (2026-11-20 14:32 → 2026-11-21 03:47) | `bn_depth_update` 368 rows/s avg, 7 377 max/s, 2 482/s max 1-min avg; `bn_book_ticker` 327/s avg, 4 673 max/s; `bn_book_l2` ≈ 15/s; `bn_agg_trade` ≈ 10/s; `bn_mark_price` ≈ 2.4/s | QuestDB `SAMPLE BY 1s` |
| Depth rows per Binance diff message | 6.38 → about 58 depth msgs/s; **about 415 bus messages/s in total** on average | 300 k-row sample |
| QuestDB storage | 17 GB in total; `ct_tick` 7.3 GB / 202 M rows; `bn_*` ≈ 3.2 GB for 13.2 h (≈ 6 GB/day); `bn_depth_update` ≈ 80 B/row | `table_partitions()` |
| QuestDB history | data dir and container created **2026-11-20 14:28**, so `bn_*` starts 2026-11-20 14:32. All tables are WAL, `DEDUP` except `bn_collector_event` and `ct_backfill_log`, **no TTL**, partitions DAY (`bn_*`, `ct_tick`) or MONTH (`at_*`) | `tables()` |
| Host | 8 cores, 30 GB RAM (24 GB available), 522 GB free of 600 GB; load average 13–14 during the dump; QuestDB container memory limit 6 GiB | `free`, `df`, `docker stats` |
| WAN round trip | TCP connect to the Event Hub namespace 72 ms, TLS 232 ms; Fabric SQL `SELECT 1` 70 ms p50; Fabric SQL connect 0.6–0.8 s. OneLake region **southeastasia** | curl, mssql-python |
| Fabric SQL insert, synthetic `bn_book_ticker` rows (`bulkcopy`, tuples) | 1 k rows 0.87–1.76 s; 10 k rows 1.1–1.2 s; 100 k rows 3.5–4.4 s (22–29 k rows/s). Each call pays about 0.8 s fixed (own connection) | `zz_design` scratch |
| Fabric SQL insert, `bulkcopy_arrow` | 100 k synthetic rows 1.7 s (58 k rows/s); **300 k real `bn_depth_update` rows: columnstore 5.95 s (50 k/s), PK rowstore 4.8 s (62 k/s)** | `zz_design` |
| Single-row `INSERT` | 74 ms p50 (one round trip); `executemany` of 1 k rows 4.9 s, so never row by row | `zz_design` |
| Idempotent reload | the same 300 k rows again into the PK table `WITH (IGNORE_DUP_KEY = ON)`: 15 s, **row count unchanged** | `zz_design` |
| Stage + anti-join dedup | 10 k rows (half duplicates) into a PK table: 1.6 s | `zz_design` |
| Fabric storage of real `bn_depth_update` | **columnstore 6.0 MB per 300 k rows (≈ 21 B/row)**; PK rowstore with PAGE compression 14.3 MB (≈ 48 B/row); QuestDB ≈ 80 B/row | `dm_db_column_store_row_group_physical_stats`, `allocation_units` |
| Fabric SQL DB state | edition `FabricSQLDB`, compat 170, RCSI on, 47 MB used, **no `market`/`trading`/`bars`/`archive`/`meta` schemas yet** (the dump is still preparing), no partition functions, OneLake mirroring (change feed) active | catalog views |

**Fabric objects I created and dropped.** Schema `zz_design`, owned by `dbo` (`CREATE SCHEMA … AUTHORIZATION dbo` is required: the service principal cannot own a schema, error "Server identity is not configured"). Tables `bt_heap`, `bt_cci`, `bt_pk`, `stg`, `du_cci`, `du_pk`, with at most 300 k rows each. Everything was dropped in `finally` blocks and the absence of `zz_design` was verified afterwards. Nothing was written to QuestDB, Kusto or Eventstream.

## 2. Target state

```mermaid
flowchart LR
  subgraph Sources
    CT[cTrader Open API<br/>icmarketssc 41, 10026 · acgmarkets 136]
    BN[Binance USD-M WS/REST<br/>XAUUSDT XAGUSDT PAXGUSDT XAUTUSDT]
    JRN[(bot journals<br/>SQLite, per instance)]
  end

  subgraph Host["VPS (single host)"]
    CTC[ctrader-collector@<br/>depth + spot, ts_recv]
    BNC[binance-collector@]
    TWS[trade-warehouse sync<br/>cron 5 min]
    BUS[[NATS JetStream<br/>MD_CTRADER · MD_BINANCE · OPS · TR<br/>file store, 72 h / 60 GB, dedup 2 min]]
    QW[qdb-writer<br/>durable consumer, ack after 2xx]
    QDB[(QuestDB 10.1<br/>HOUR partitions, TTL 23 h<br/>ct_depth ct_spot bn_* at_* ops)]
    FS[fabric-shipper<br/>Arrow bulk copy, 1–5 min batches]
    EF[es-forwarder<br/>cTrader JSON as today]
    BOT[autotrade ax1m…ax1h]
    WEB[webapp /status, terminal]
    EXP[export_flat → SQLite bars]
  end

  subgraph Fabric["Microsoft Fabric"]
    ES[Eventstream dom_stream]
    EH[(Eventhouse dom_ctrader<br/>agg_dom)]
    SQL[(Fabric SQL axioma-research<br/>market · trading · bars · archive · ops · meta)]
    OL[(OneLake Delta mirror<br/>Spark · Power BI · SQL endpoint)]
  end

  CT --> CTC --> BUS
  BN --> BNC --> BUS
  JRN --> TWS --> BUS
  BUS --> QW --> QDB
  BUS --> FS --> SQL --> OL
  BUS --> EF --> ES --> EH
  QDB -->|slot close, ≤ 24 h| BOT
  EH -.->|warm-up > 24 h, fallback| BOT
  QDB --> EXP
  QDB --> WEB
  EH -.-> WEB
  SQL --> RES[research/]
  SQL --> SC[scorecard, reports]
```

Write once: each collector has exactly one output, the bus. Everything else is a consumer with its own
durable cursor and can be stopped, replayed or rebuilt independently.

## 3. Design questions

### 3.1 Event backbone: where is the single write?

| | (a) Eventstream / Event Hub for all collectors | (b) local broker, two or three consumers | (c) hybrid: dual-write from collectors |
|---|---|---|---|
| Hot-path latency | collector flush (0.25 s) + 72 ms RTT + Eventstream hop + a consumer back over the WAN + QuestDB. Expected ≥ 0.5–1 s p50 and several s p99 (the Kusto path measures 0.76–0.93 s p50, 2.3 s p99, 38 s max). **Not measured** for a custom-endpoint consumer | publish ≈ sub-ms + writer batch 50–100 ms + WAL apply. Expected p50 ≈ 0.1–0.15 s, p99 < 0.5 s (today's direct Binance path: 47–347 ms) | local leg as in (b) |
| WAN loss | **the hot store goes dark**: bots blind although the broker feed is local | only the Fabric copy is delayed; JetStream buffers | hot path fine; the Fabric leg needs its own buffer in every collector |
| Durability / replay | Eventstream retention (repo: 1 day, `eventThroughputLevel` Low; to verify); replay by consumer group | local file log, 72 h / 60 GB, per-consumer cursors, replay by sequence or time; single disk, no replica | none locally; each collector must buffer |
| Backpressure when Fabric is down | the producer blocks or fails: today the cTrader collector **exits 1 on a failed send** (`main.py` `run_timer` errback) | the shipper stops acking; the log grows; collectors are unaffected | the collector must handle it, i.e. complexity in every collector |
| Cost / throughput | Binance adds ≈ 415 msg/s, ≈ 0.2 MB/s avg, ≈ 2 MB/s peak, ≈ 17 GB/day of JSON traffic billed as Eventstream CU (rate unknown); well inside "Low" throughput if Low ≈ 10 MB/s (verify) | zero Azure cost for the bus; Fabric cost = shipper inserts (SQL DB CU) + the existing cTrader Eventstream traffic | as (a) for Fabric |
| Ops on one VPS | nothing new locally | one container (~50–100 MB RAM), three small services | none new, but two sinks in two codebases (Twisted, asyncio) |
| Exactly-once | at-least-once + dedup in sinks | at-least-once + `Nats-Msg-Id` dedup (2 min window) + idempotent sinks | two independent writes can diverge (one succeeds, one fails), **not "written once"** |

**Recommendation: (b), with Eventstream kept as a downstream sink for cTrader (`es-forwarder`).**
It is the only option where live trading does not depend on the WAN and Fabric outages cannot stall
or kill a collector. It meets "written once". It also lets every cut-over in §10 be replayed.

Broker choice within (b):

| | NATS JetStream | Redpanda (Kafka API) | Redis Streams |
|---|---|---|---|
| Footprint | single Go binary, ~50–100 MB | Seastar, wants pinned cores and ≥ 1–2 GB; runnable with `--smp 1 --overprovisioned` | in-memory; backlog limited by RAM |
| Dedup | built in (`Nats-Msg-Id`, duplicate window) | idempotent producer (per session only) | none |
| Backlog of a 2-day Fabric outage (≈ 10–35 GB) | file store, s2 compression | fine | does not fit sensibly in RAM |
| Python | `nats-py` (asyncio) | `confluent-kafka` | `redis` |
| Ecosystem bonus | — | Kafka API matches Eventstream's Kafka endpoint (MirrorMaker-style shipping) | — |

→ **NATS JetStream.** It is the smallest operational surface on a loaded 8-core host, has native dedup,
and stores a disk-backed backlog. Redpanda is the fallback if we later want Kafka-protocol tooling.

Streams and consumers:

| JetStream stream | Subjects | Limits | Durable consumers |
|---|---|---|---|
| `MD_CTRADER` | `md.ctrader.>` | file, s2, max_age 72 h, max_bytes 10 GB, discard old, dup window 2 min | `qdb_writer`, `fabric_shipper`, `es_forwarder` |
| `MD_BINANCE` | `md.binance.>` | file, s2, max_age 72 h, max_bytes 50 GB, discard old, dup window 2 min | `qdb_writer`, `fabric_shipper` |
| `OPS` | `ops.>` (collector events, gaps, resyncs) | 7 d, 1 GB | `qdb_writer`, `fabric_shipper` |
| `TR` | `tr.>` (journal rows, published by the trade-warehouse sync) | 7 d, 2 GB | `qdb_writer`, `fabric_shipper` |

Consumers are pull-based with explicit ack and `max_ack_pending` sized for batches. A sink acks only
after its sink confirmed (QuestDB HTTP 2xx; Fabric commit; Event Hub `send_batch` returned).

Clocks: every event carries `ts_exch`, `ts_event` and `ts_recv` (§5). The cTrader collector today
stamps **only** the latest broker spot timestamp onto depth events and has no local receive time
(`collector/main.py:on_depth`, `aggregate.py`). Adding `ts_recv` is decision D5 and is additive.

### 3.2 Fabric landing

**Can Eventstream write to a Fabric SQL database?** As far as I know, no. The Eventstream destinations
I know of are Eventhouse (direct or processed ingestion), Lakehouse (Delta), Activator, custom
endpoint (Event Hub/Kafka/AMQP consumer) and derived stream. A SQL database destination is not among
them. **To verify in the Eventstream editor → Add destination.** Even if one appears, it would be a
row-insert path with unknown batching. The measured direct bulk copy is cheap and fully under our
control.

| Data class | Permanent store | Why |
|---|---|---|
| All market streams (`ct_depth`, `ct_spot`, `bn_*`), historical ticks (`ct_tick`) | **Fabric SQL `market.*`** | owner's choice; one SQL surface for research; mirrored to OneLake Delta for Spark and Power BI |
| Trading (`at_*`) | **Fabric SQL `trading.*`** | low volume, relational |
| Bars (`metrics_1m…1h`) | **Fabric SQL `bars.*`** (+ SQLite for the webapp) | research input |
| Binance archive datasets | **Fabric SQL `archive.*`** | already in the dump contract |
| Collector and ops events | **Fabric SQL `ops.*`** | debugging gaps after 24 h |
| cTrader depth, real time | **Eventhouse `dom_ctrader.agg_dom`** (unchanged, via `es-forwarder`) | the KQL consumers keep working; warm-up and fallback for bots; decision D4 on its future |
| Lakehouse | none new; OneLake gets the SQL DB mirror for free | avoids a third copy |

**Landing path for high-rate streams: the direct shipper.** It works as follows:

1. Pull up to N messages per subject group from JetStream and explode them into rows (the same row
   builders as `qdb-writer`, in a shared library).
2. Build a `pyarrow.Table` per target table and call `cursor.bulkcopy_arrow('market.<t>', tbl)`.
3. **Idempotency:** a clustered PK on the natural key `WITH (IGNORE_DUP_KEY = ON)` drops duplicates
   inside the bulk insert (verified: a 300 k-row replay left the count unchanged).
   For columnstore tables, which cannot carry `IGNORE_DUP_KEY`, use the measured alternative: bulk
   copy into `stage.<t>`, then one transaction runs `INSERT … SELECT … WHERE NOT EXISTS` (restricted to
   the batch's `ts` range) and clears the stage.
4. Write the high-water mark into `meta.ship_offset(stream, consumer, last_seq, last_ts, rows, at)`,
   then ack JetStream. A crash between commit and ack causes a redelivery, which step 3 absorbs.
5. Cadence: one worker thread per table. Batch every **60 s** (default; decision D2), or at 200 k rows.
   At the measured 50–60 k rows/s and ≈ 0.8 s fixed cost per call, the worst observed minute
   (`bn_depth_update` 2.5 k rows/s ≈ 150 k rows) ships in about 3–4 s.

**Table design.**

- Every time column is `datetime2(6)` UTC. Names: `ts` (primary exchange time), `ts_event`,
  `ts_recv`, `ts_ingest` (shipper commit, default `sysutcdatetime()`).
- Natural-key PKs:

  | Table | PK |
  |---|---|
  | `market.bn_book_ticker` | `(symbol, update_id)` |
  | `market.bn_agg_trade` | `(symbol, agg_id)` |
  | `market.bn_depth_update` | `(symbol, final_update_id, side, price)` |
  | `market.bn_depth_snapshot` | `(symbol, snapshot_id, side, level)` |
  | `market.bn_book_l2` | `(symbol, final_update_id)` |
  | `market.bn_mark_price` | `(symbol, ts)` |
  | `market.ct_depth` | `(account, symbol_id, event_seq)` |
  | `market.ct_spot` | `(account, symbol_id, ts, seq)` |
  | `market.ct_tick` | `(ts, broker, symbol_id, side, price)` |

  `ct_tick` keeps today's QuestDB dedup key.
- **Storage format:** PK rowstore with `DATA_COMPRESSION = PAGE` for everything except the two
  heaviest tables. Measured ≈ 48 B/row for depth.
  For `bn_depth_update` and `bn_book_ticker`, choose between columnstore (≈ 21 B/row, stage + anti-join
  dedup) and PK rowstore. This depends on whether **OneLake mirroring supports clustered columnstore
  tables** (unknown U3; mirroring from Azure SQL historically excluded some table shapes). Both
  `zz_design` test tables showed `is_replicated = 0` and no change-feed session within 90 s, which
  proves nothing. Verify in the Fabric UI's replication status on a real table.
- **Volume:** ≈ 32 M depth rows/day, 28 M book_ticker rows/day, ≈ 1.3 M l2 rows/day, ≈ 0.6 M cTrader
  events/day. That is ≈ 1.7 GB/day with columnstore for the two heaviest tables, or ≈ 3.3 GB/day as
  all PK rowstore. Against the 3 TB cap that is ≈ 4.8 years or ≈ 2.5 years. Decision D3.
- **Partitioning:** none at first (no partition functions exist; PK order on `ts` within symbol gives
  range seeks; columnstore segment elimination on `ts`). Revisit at more than about 1 TB.
- **Retention:** none (permanent).

**Existing Eventhouse and Kusto consumers.** The `es-forwarder` re-publishes the exact JSON body the
collector sends today (same partition key `<account>-<symbolId>`, same endpoint). `agg_dom` and its
consumers (bots, export_flat, webapp, trade_warehouse quotes, research) therefore see no change at
cut-over. The forwarder adds one local hop, expected < 50 ms. They are then repointed one by one
(§3.5). The one-off history copy of `agg_dom` into `market.ct_depth` (2026-11-05 →) is part of
phase P5, because the dump contract does not include it.

### 3.3 QuestDB: 24 h maximum

**Semantics (QuestDB TTL, to verify on 10.1 in a scratch container, U5):**

- TTL drops **whole partitions** once the partition's entire time range is older than TTL, measured
  against the table's latest timestamp.
- The TTL must be a whole multiple of the partition unit.
- With `PARTITION BY DAY` a "24 h" TTL keeps up to about 48 h.
- Eviction happens when the table is written. A table that receives no writes (for example `at_*`
  over a weekend) keeps its old partitions.

**Recommendation:**

- `PARTITION BY HOUR TTL 23 HOURS WAL` on every table. The oldest retained partition starts after
  `max_ts − 24 h`, so no row is ever older than 24 h relative to the newest row. `TTL 24 HOURS` would
  allow 24–25 h; that is decision D8.
- **Wall-clock backstop:** a 10-minute job (`qdb-retention`) runs
  `ALTER TABLE t DROP PARTITION WHERE ts < dateadd('h', -24, now())` on every table. This enforces 24 h
  even on idle tables and against future-stamped rows.

Syntax (verify): `CREATE TABLE … TIMESTAMP(ts) PARTITION BY HOUR TTL 23 HOURS WAL DEDUP UPSERT KEYS(…)`.
On existing tables: `ALTER TABLE t SET TTL 23 HOURS`. The partition unit cannot be changed with ALTER,
so every table is recreated.

**Table migration (per table, zero loss because the bus replays):**

1. Pause the `qdb_writer` consumer. The bus buffers; collectors are unaffected.
2. `RENAME TABLE t TO t_old`.
3. `CREATE TABLE t (…) … PARTITION BY HOUR TTL 23 HOURS WAL DEDUP UPSERT KEYS(…)`.
4. `INSERT INTO t SELECT * FROM t_old WHERE ts >= dateadd('h', -24, now())`.
5. Resume the consumer. It redelivers from its cursor, and DEDUP absorbs the overlap.
6. Verify the counts per hour (`t` vs `t_old`, last 24 h), then `DROP TABLE t_old`. Fabric holds the history.

For bot-critical tables (`ct_depth`), do this only while the bots are on the KQL source or the market is closed.

| Table | Hot (QuestDB) | Note |
|---|---|---|
| `bn_*` (7 tables) | HOUR + TTL 23 h | `bn_collector_event` → `ops_collector_event` (dedup key `ts, symbol, kind`) |
| `ct_depth`, `ct_spot` (new) | HOUR + TTL 23 h | from the bus |
| `at_*` (9 tables) | HOUR + TTL 23 h | execution monitoring of the last day only; scorecard → Fabric |
| `ct_tick`, `ct_backfill_log` | **dropped** from QuestDB | Fabric-only (`market.ct_tick`, `meta.ct_backfill_log`) |

**Ordering constraint (gate for P9):**

- (1) the dump's per-day row-count and checksum verification in `meta.load_log` passes for every table and day;
- (2) the fan-out to Fabric has been live ≥ 7 days with zero missing hours (§8 check);
- (3) every reader of data older than 24 h has been repointed: scorecard, research loaders incl.
  `binance_wide/live.py` and `ctick.py`, backfill, export_flat backfill, bot warm-up.

The live `bn_*` data since 2026-11-21 is **input to the sealed Binance confirmation (2027-01-08)**. It
must be in Fabric and verified before any TTL.

### 3.4 Live trading on QuestDB

What the bots need: per stream and slot, the 10 s buckets (last book state by `(timestamp, eventSeq)`,
event count) and a watermark (`ctrader_autotrade/autotrade/kql_source.py` query and `reference_rows()`).

Design:

- New source `"questdb"` in `[data]`, `kql_source.py`'s sibling `qdb_source.py`.
- It reads raw rows `SELECT ts, event_seq, symbol_id, best_bid, best_ask FROM ct_depth WHERE account = … AND ts >= … AND ts < …`
  over PG wire or HTTP. A slot fetch is about 2 slots × 3 events/s per stream, i.e. ≤ 2 k rows.
- Buckets come from the existing `reference_rows()`, which is identical by construction to the KQL
  semantics incl. tie-breaks. Avoid QuestDB `SAMPLE BY … last()`, whose tie order is not guaranteed.
- Watermark = `max(ts)` per stream. Over a weekend it is NULL instead of Friday's close. `stream_state`
  treats both as `stale`, so the behaviour is unchanged.
- **Warm-up > 24 h stays on KQL** (ax1h `history_minutes` = 30 bars × 60 + 240 = 34 h; ax30m 22 h;
  `timeframe.py:102`). The source becomes "KQL for history, QuestDB for slots". If Eventhouse is ever
  retired (D4), warm-up moves to Fabric SQL `market.ct_depth` with the same raw-row query.
- **Fallback:** `fallback = "kql"`. If QuestDB is unreachable or the watermark is stale at `deadline_s`,
  fetch the slot from KQL. Journal the source per slot (`Bucket.source` already exists).
- **Latency gain:** `data.grace_s` 2 s (1m) and 3 s (5m) → about 0.5–1 s after 1 week of observed
  QuestDB lag p99. Entry-delay cost on ax1m is −0.42 bp/trade (SYSTEM_MAP §9), so roughly 1.5–2.5 s
  earlier decisions are worth measuring, not assuming.
- **Parity:**
  - (i) New read-only CLI `autotrade qdb-check --verify --against-kql`: for the last N hours, buckets
    from both sources must match exactly (best_bid, best_ask, events) for every closed slot, and
    `eventId` sets must be equal. ≥ 3 trading days, 100 %.
  - (ii) Shadow: each bot journals `kql` and `questdb` buckets side by side for 1 week, and `parity.py`
    on the journal shows no change in drift.
  - (iii) Cut over ax1m first, then ax5m, then the rest. Each restart happens when flat.

### 3.5 Other consumers

| Consumer | Today | Target | First-class store |
|---|---|---|---|
| `webapp/export_flat.py` (bars to SQLite) | Kusto `agg_dom` | live: QuestDB `ct_depth` (2 slots + 240 min VAP < 24 h); backfill: Fabric `market.ct_depth`; writes SQLite (webapp) **and** Fabric `bars.metrics_<tf>` | QuestDB (live) / Fabric (history) |
| `webapp/queries.py`, terminal, `/status` KQL section | Kusto | ≤ 24 h ranges from QuestDB; longer from Eventhouse (or Fabric after D4) | QuestDB |
| `tools/trade_warehouse sync` (journals → `at_*`) | QuestDB, 5-min cron | keep the journal as source of truth (bots unchanged); sync publishes rows to `tr.*` → `qdb-writer` (`at_*`, 24 h) + shipper (`trading.*`) | Fabric |
| `trade_warehouse scorecard` (Monday, 1 week) | QuestDB `at_*` | Fabric `trading.*` (must move before TTL) | Fabric |
| `trade_warehouse/quotes.py` | Kusto `agg_dom` | QuestDB when ≤ 24 h, else Fabric | Fabric |
| `tools/ctrader_backfill` | QuestDB `ct_tick` | Fabric `market.ct_tick` by Arrow bulk copy into a PK `IGNORE_DUP_KEY` table; with `ct_spot` live (D6) the daily top-up becomes a reconciliation check | Fabric |
| `research/leadlag/kusto.py`, `questdb.py`, `binance_wide/ctick.py`, `binance_wide/live.py`, `binance1m/cfd.py` | Kusto / QuestDB | one `research/common/fabric.py` loader (parquet cache unchanged); **the sealed confirmation needs a loader-equivalence test and a deviation note** | Fabric |
| Grafana (Infinity → QuestDB) | QuestDB | unchanged, 24 h dashboards only | QuestDB |

### 3.6 Failure modes

| Failure | Effect | Handling | Alert |
|---|---|---|---|
| Fabric SQL down or throttled | Fabric copy delayed | shipper retries with backoff, no ack; JetStream buffers 72 h / 60 GB (≈ 3 days at ≈ 17 GB/day raw, more with s2) | shipper lag > 15 min warn, > 2 h crit |
| WAN loss | Fabric and Eventhouse delayed; **bots keep trading on QuestDB**; KQL fallback unavailable | as above; es-forwarder catches up in order per partition | as above + forwarder lag |
| Eventstream down | `agg_dom` delayed | forwarder retries; JetStream holds it | forwarder lag |
| JetStream down | collectors cannot publish | collector buffers in memory (bounded, like the Binance sink's 2 M rows), exits 1 after N s, systemd restarts; JetStream as `restart: always` container | bus unreachable = crit |
| QuestDB restart or WAL suspended | hot store stale; bots fall back to KQL per slot | `qdb_writer` stops acking and resumes from its cursor; DEDUP absorbs replays; `wal_tables().suspended` monitored | table freshness > 5 s crit (open market) |
| Backlog limit reached | **oldest unshipped events discarded** (Fabric gap; QuestDB unaffected) | alert at 50 % of `max_bytes`; gap repair from Binance REST is impossible, from cTrader only via the tick API (`ct_tick`) | bytes > 50 % warn, > 80 % crit |
| Host disk | everything | JetStream ≤ 60 GB + QuestDB ≈ 10 GB (24 h + WAL) vs 522 GB free | disk < 20 % free warn |
| Host lost | unshipped tail lost (normally ≤ the 1–5 min batch) | accepted; single host by design | — |
| Duplicate or replayed events | none visible | `Nats-Msg-Id` (2 min) + QuestDB DEDUP + Fabric PK `IGNORE_DUP_KEY` / anti-join; Eventhouse: duplicates possible, dedup at query by `eventId` | — |
| Bad timestamps (1 379 null or 1970 rows seen in `agg_dom`) | broken partitions | envelope validation: `ts_recv` mandatory; out-of-range `ts_exch` → `ops.reject` subject, not dropped silently | reject count > 0 warn |

**Status page (`webapp/status.py`) additions:**

- **bus** (per stream bytes and msgs, per-consumer `num_pending`, oldest unacked age);
- **questdb** (up, per-table `now − max(ts)`, `wal_tables()` suspended / `errorMessage`, oldest
  partition age ≤ 24 h);
- **fabric** (`meta.ship_offset` age per table, last error, Fabric `max(ts)` per table);
- **eventstream** (forwarder lag; existing KQL section unchanged);
- **disk** (/ and the JetStream dir).

### 3.7 Code layout and naming

- New package `dataplane/` in this repo: `envelope.py`, `schemas/`, `rows/` (event → table rows,
  shared by both writers), `bus.py`, `qdb_writer/`, `fabric_shipper/`, `es_forwarder/`, `retention/`.
- The cTrader collector lives in `/root/data-mining-project` (separate repo). It gets a `BusSink` with
  the same interface as `EventHubSink`: `send(record, partition_key)`, `flush`, `close`, raising on
  failure.
- Subjects: `md.<venue>.<kind>.<instrument>`. Examples: `md.ctrader.depth.icmarketssc.48664595.41`,
  `md.ctrader.spot.acgmarkets.49208255.136`, `md.binance.book_ticker.XAUUSDT`,
  `md.binance.depth_update.XAUUSDT`, `ops.binance.collector_event.XAUUSDT`, `tr.ax1m.fill`.
- QuestDB tables: `<venue>_<kind>` (`ct_depth`, `ct_spot`, `bn_*` unchanged, `at_*` unchanged,
  `ops_collector_event`).
- Fabric tables: `<schema>.<same name>`. Shipper bookkeeping lives in `meta.*`; staging in `stage.*`.
- Columns: snake_case; times `ts*` as UTC microseconds (`datetime2(6)` in SQL, `TIMESTAMP` in QuestDB).

## 4. Stream and table map

| Stream (subject) | Producer | Hot store (QuestDB, ≤ 24 h) | Permanent store (Fabric) | Consumers |
|---|---|---|---|---|
| `md.ctrader.depth.*` | ctrader-collector@ | `ct_depth` (agg fields + `bids`/`asks` as JSON varchar, `ts_recv`) | `market.ct_depth`; Eventhouse `agg_dom` via es-forwarder | bots (slots), export_flat, webapp, quotes, research |
| `md.ctrader.spot.*` (new, D6) | ctrader-collector@ | `ct_spot` (bid, ask, `ts`, `ts_recv`) | `market.ct_spot` | research, reconciliation with `ct_tick` |
| (history) | ctrader_backfill (cron) | — | `market.ct_tick`, `meta.ct_backfill_log` | research |
| `md.binance.book_ticker.*` | binance-collector@ | `bn_book_ticker` | `market.bn_book_ticker` | research, live features |
| `md.binance.depth_update.*` (one msg per diff) | binance-collector@ | `bn_depth_update` (one row per level) | `market.bn_depth_update` | research |
| `md.binance.depth_snapshot.*` | binance-collector@ | `bn_depth_snapshot` | `market.bn_depth_snapshot` | research, book rebuild |
| `md.binance.book_l2.*` (derived **in the collector**, decision of P3: see below) | binance-collector@ | `bn_book_l2` | `market.bn_book_l2` | research, live features |
| `md.binance.agg_trade.*` | binance-collector@ | `bn_agg_trade` | `market.bn_agg_trade` | research |
| `md.binance.mark_price.*` | binance-collector@ | `bn_mark_price` | `market.bn_mark_price` | research |
| `ops.*.collector_event.*` | both collectors | `ops_collector_event` | `ops.collector_event` | status page, gap audits |
| `tr.<instance>.<kind>` | trade-warehouse sync (from journals) | `at_*` | `trading.at_*` | execution monitoring (hot), scorecard, reports (Fabric) |
| (batch) | export_flat | — (SQLite `metrics_*` for the webapp) | `bars.metrics_<tf>` | research, webapp |
| (batch) | dump / archive fetchers | — | `archive.*` | research |

**`binance.book_l2` (decided in P3).** The collector derives it from the order book it already keeps (the
snapshot plus `pu`-chain procedure, `binance_collector/book.py`) and publishes it as its own type
`binance.book_l2` (one message per applied depth diff, top 10 levels per side, best first, plus the
sums, `mid` and `microprice` the table has today; schema `dataplane/schemas/binance.book_l2/v1.json`,
golden `dataplane/tests/golden/binance.book_l2.v1.json`; `ts_exch` = `T`, `ts_event` = `E`, `ts_recv` = the
diff's receipt). QuestDB (`bn_book_l2`) and Fabric (`market.bn_book_l2`) get it through the bus like every
other type. Why not derive it in the qdb-writer: the book is state (snapshot, `pu` chain, resync after a
gap), and a sink that rebuilds it would have to replay the stream from a snapshot after every restart, and
the Fabric shipper would need the same logic; a derived row in the stream is stateless for every consumer and
byte-identical to today's. Cost: about 10 more messages per second per symbol (one per diff), well inside the
§6 budget. Consequence: replaying history cannot rebuild a book without the collector's snapshots, which are
on the bus too (`binance.depth_snapshot`).

## 5. Event envelope v1

JSON (UTF-8), one message per source message. JetStream header `Nats-Msg-Id = "<type>:<key>"`.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `v` | int | yes | envelope version (1) |
| `type` | string | yes | e.g. `ctrader.depth`, `binance.depth_update` (equals subject kind) |
| `sv` | int | yes | payload schema version for `type` |
| `key` | string | yes | natural dedup key, unique per `type`: `ctrader.depth` `<account>-<symbolId>-<eventSeq>` (today's `eventId`); `binance.book_ticker` `<SYMBOL>:<u>`; `binance.depth_update` `<SYMBOL>:<u>`; `binance.agg_trade` `<SYMBOL>:<a>`; `binance.mark_price` `<SYMBOL>:<E>`; `binance.depth_snapshot` `<SYMBOL>:<lastUpdateId>:<recv_us>`; `binance.book_l2` `<SYMBOL>:<u>` |
| `src` | string | yes | producer instance, e.g. `binance-collector@XAUUSDT` |
| `run` | string | yes | producer run id (uuid4 per process start) |
| `pseq` | int | yes | producer sequence within `run`, +1 per message; a gap means lost messages |
| `ts_exch` | int µs or null | yes | exchange/transaction time (Binance `T`; cTrader spot `timestamp`; for cTrader depth the latest spot timestamp, see `ts_exch_src`) |
| `ts_exch_src` | string | no | `exchange` (default) or `last_spot` (cTrader depth) |
| `ts_event` | int µs or null | yes | venue event time (Binance `E`; null for cTrader) |
| `ts_recv` | int µs | yes | local `time.time_ns()//1000` at message receipt, before parse |
| `ts_pub` | int µs | yes | publish time |
| `payload` | object | yes | type-specific, schema `dataplane/schemas/<type>/v<sv>.json` |

Evolution rules:

- Additive payload fields keep `sv`. Renames or type changes bump `sv`, and writers accept `sv` and `sv−1`.
- Envelope changes bump `v` (rare).
- Sinks add columns (QuestDB ILP auto-adds; Fabric `ALTER TABLE ADD` by the shipper's migration step,
  never implicit).
- Every schema has a JSON Schema file plus a golden-sample test.

## 6. Throughput and storage budget

| Item | Average | Peak | Daily |
|---|---|---|---|
| Bus messages | ≈ 425/s (415 Binance + 10 cTrader) | ≈ 5 k/s for 1 s | ≈ 37 M msgs, ≈ 17 GB JSON (s2: est. 4–6 GB) |
| QuestDB rows | ≈ 750/s | ≈ 12 k/s | ≈ 65 M rows, ≈ 6–7 GB; **24 h cap ⇒ ≈ 7 GB steady** (today 17 GB and +6 GB/day) |
| Fabric rows | ≈ 750/s | batched | ≈ 65 M rows; 1.7 GB (columnstore heavy tables) or 3.3 GB (rowstore) |

Rates were measured on Friday afternoon to Saturday; weekday peaks may be higher. Headroom is
≥ 20× on the Fabric insert path and ≥ 100× on JetStream.

## 7. Security

- Bus and QuestDB bind to 127.0.0.1 only.
- The shipper and forwarder use the existing service principal with `.env` parsed in-process (the
  `tools/fabric_sink/config.py` pattern), never logged.
- `CREATE SCHEMA … AUTHORIZATION dbo` (the service principal cannot own schemas).

## 8. Verification checks (reused by gates and the status page)

- **Hourly completeness:** per table and hour, QuestDB count vs Fabric count (while both overlap) and
  vs bus `pseq` continuity. Zero gaps for 7 days is the P9 gate.
- **Key equality:** the `eventId` set of `ct_depth` equals that of `agg_dom`, per stream and hour.
- **Lag SLOs:** `ts_recv` → QuestDB visible p99 < 500 ms; → Fabric commit p99 < batch + 60 s;
  → `agg_dom` unchanged vs §1 (+ < 50 ms).

## 9. Unknowns to verify

| # | Unknown | How |
|---|---|---|
| U1 | Eventstream destination list (SQL DB?) and current throughput level / retention (repo, 2026-11-05: Low, 1 day) | Fabric UI, read-only |
| U2 | Fabric capacity SKU and CU headroom; CU cost of continuous SQL DB inserts (prevents auto-pause) and Eventstream traffic | Capacity Metrics app |
| U3 | OneLake mirroring of columnstore tables, of PK-less tables and of `IGNORE_DUP_KEY` PKs | create a real table in P4, check replication status |
| U4 | Latency of an Eventstream custom-endpoint consumer (only relevant if option (a) is reconsidered) | optional spike |
| U5 | QuestDB 10.1 TTL syntax, multiple-of-partition rule, eviction trigger without writes, interplay with DEDUP | scratch QuestDB container on another port and data dir |
| U6 | Where live Binance data before 2026-11-20 14:32 went (QuestDB data dir recreated 14:28 that day) | owner / ops history |
| U7 | Dump status: no `market`/`trading`/… schemas existed at 03:5x UTC | dump worker report |
| U8 | Whether the bot's `parity.py` plus `qdb-check` is sufficient for the owner as the feature-identity proof | owner |

## 10. Migration plan

Each phase is one worker, one branch, independently revertible. Tiers: scout (lookup), implementer
(clear spec), architect (ambiguous or risky).

| Phase | Work | Tier | Gate to pass | Rollback | Owner decision? |
|---|---|---|---|---|---|
| **P0** Verify | U1, U2, U3 (on a real table), U5 (scratch QuestDB container), U6 | scout (U1, U2, U6), architect (U3, U5) | findings written into this doc | — | none |
| **P1** History in Fabric | the running dump: `ct_tick`, `bn_*`, `at_*`, `metrics_*`, archive → Fabric with per-day count and checksum in `meta.load_log` | implementer (running) | 100 % of table-days verified | drop the Fabric tables | none |
| **P2** Bus + library | JetStream container (127.0.0.1, file store, limits §3.1), `dataplane/` envelope, schemas, row builders, tests; soak at 10 k msg/s synthetic; restart survival | implementer | soak passes; no service touched. **Status 2026-11-21: PASSED** on branch `feat/dataplane-bus` (not merged): `nats:2.15.2` container running on 127.0.0.1, streams provisioned, 10 k msg/s x 120 s soak with 0 loss and p99 177 ms, restart test with 0 loss (see `dataplane/README.md`, CHANGELOG) | `docker rm`; delete package | **D1** (approved 2026-11-21) |
| **P3** Binance via bus | collector `SINK=bus` (single write); `qdb-writer` → shadow tables `bn_*_v2` for 48 h while the collector **temporarily** also writes directly; then the collector goes bus-only and the writer targets `bn_*` | implementer. **Status 2026-11-21: BUILT, awaiting deploy** on branch `feat/binance-via-bus` (collector `SINK=questdb\|both\|bus`, `binance.book_l2` type, `qdb-writer`, `python -m dataplane.check_p3`, deploy steps in `dataplane/README.md`); the 48 h parallel run has not started | per-minute counts equal; key sets equal; visibility p99 < 500 ms; collector restart and writer restart both lose nothing | `SINK=questdb` env and restart (one line) | none |
| **P4** Fabric shipper | `fabric-shipper` for `bn_*` + ops → `market.*` (Arrow bulk copy, PK `IGNORE_DUP_KEY` or stage + anti-join per D3), `meta.ship_offset` | implementer (+ architect review of the idempotency) | 3 days of hourly counts equal to QuestDB; 2 h forced stop catches up | stop the service; the bus retains | **D2, D3** |
| **P5** cTrader via bus | `BusSink` in the collector (other repo) + `ts_recv` (D5) + optional spot stream (D6); `es-forwarder` → existing Eventstream; `qdb-writer` → `ct_depth`; shipper → `market.ct_depth`; one-off `agg_dom` history → `market.ct_depth` | architect (Twisted + asyncio bridge) then implementer | `agg_dom` per-stream, per-minute counts and `eventId` sets unchanged over 48 h; Kusto lag p50 within +50 ms; `ct_depth` key set equals `agg_dom` | collector env back to the Event Hub sink; restart when the market is closed | **D5, D6** |
| **P6** Bots on QuestDB | `qdb_source.py`, `qdb-check --verify --against-kql`, fallback, shadow journaling; ax1m → ax5m → rest; then lower `data.grace_s` | architect (gating, timing) + implementer | 100 % bucket parity ≥ 3 trading days; `parity.py` drift unchanged; no rise in skipped slots or `kql_error`; one week before lowering grace | `source = "kql"` and restart when flat | none (deploy approval only) |
| **P7a** Trading data | trade_warehouse sync → `tr.*` (→ `at_*` + `trading.*`); scorecard → Fabric | implementer | Monday scorecard identical from Fabric vs QuestDB on the same week | revert the branch | none |
| **P7b** Backfill | ctrader_backfill → `market.ct_tick` | implementer | a re-run of 7 days produces zero new rows | revert | none |
| **P7c** Research loaders | `research/common/fabric.py`; repoint `leadlag`, `binance_wide` (incl. `live.py`, `ctick.py`), `binance1m` | implementer | loader output byte-identical on fixed windows; deviation note for the sealed confirmation | revert | **D10** |
| **P7d** Bars and webapp | export_flat live from QuestDB, backfill from Fabric, dual sink SQLite + `bars.*`; webapp ≤ 24 h ranges from QuestDB | implementer | a re-export of 1 day matches the current SQLite rows exactly | revert; cron unchanged | none |
| **P8** Status and alerts | §3.6 sections in `webapp/status.py` (can start after P2, grows each phase) | implementer | status shows every check green or red with a correct reason | revert | none |
| **P9** QuestDB 24 h | `qdb-retention` job; recreate every table `HOUR TTL 23 HOURS` (§3.3); drop `ct_tick` and `ct_backfill_log` | architect (ordering) + implementer | P1 verified; P4 + P5 live ≥ 7 days with zero gaps; all of P7 merged; then: oldest partition < 24 h, bots fine for 1 week | history is in Fabric; recreate the old shape and re-import ≤ 24 h from the bus | **D8** |
| **P10** Eventhouse future | keep as the real-time KQL layer, or retire (warm-up and webapp to Fabric/QuestDB, stop the forwarder) | architect | 30 days of `market.ct_depth` ≡ `agg_dom` | keep the forwarder | **D4** |

Dependencies: P0 and P1 in parallel; P2 → P3 → P4; P5 after P2 (parallel to P3 and P4, but the
shipper part after P4); P6 after P5; P7a–d after P4 (P7d also after P5), in parallel; P8 from P2 on;
P9 last; P10 any time after P9.

## 11. Owner decisions

All of D1–D10 were approved by the owner on 2026-11-21 (D1: local NATS JetStream on this host).

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Local bus on the production host | NATS JetStream (container) / Redpanda / none (Eventstream as single write) | **NATS JetStream**: smallest footprint, dedup, disk backlog |
| D2 | Fabric shipping cadence and CU budget | 1 min / 5 min / hourly (hourly may let the SQL DB auto-pause; to verify) | **60 s** to start; review CU after 1 week; fall back to 5–15 min if CU is material |
| D3 | Storage format of `bn_depth_update` and `bn_book_ticker` in SQL DB | columnstore (≈ 21 B/row, ≈ 1.7 GB/day total, mirroring TBD) / PK rowstore PAGE (≈ 48 B/row, ≈ 3.3 GB/day, 3 TB in ≈ 2.5 years) / raw depth diffs to a Lakehouse instead | **columnstore if U3 shows it mirrors; otherwise PK rowstore** and revisit at 1 TB |
| D4 | Eventhouse `dom_ctrader` after migration | keep (KQL real time, warm-up, fallback) / retire | **keep** until P10 data shows Fabric SQL fully replaces it |
| D5 | `ts_recv` in the cTrader collector (adds a column to `agg_dom`) | yes / no | **yes** (additive; needed for latency analysis) |
| D6 | Live cTrader spot stream `ct_spot` | yes / no | **yes**: live ticks without waiting for the daily backfill; the backfill becomes a check |
| D7 | Eventstream throughput level and retention | as is / raise | **as is** (the bus is the buffer); confirm U1 |
| D8 | Exact 24 h rule | `TTL 23 HOURS` (age < 24 h) / `TTL 24 HOURS` (age 24–25 h) | **23 HOURS + wall-clock backstop** |
| D9 | Source of permanent trading data | journal sync (bots unchanged) / bots publish events | **journal sync** (no change to trading code) |
| D10 | Repointing the sealed Binance confirmation's live loader to Fabric | allowed with an equivalence test + deviation note / freeze a parquet extract before TTL | **freeze an extract of the confirmation window and repoint with the test**, both |

## 12. Risks

- **The bots gain a new critical dependency (QuestDB + qdb-writer + bus).** Mitigated by the KQL
  fallback while Eventhouse stays (D4), and by staged per-instance cut-over.
- **Single host:** the bus and the hot store share a disk with everything else. The unshipped tail
  (≤ 1–5 min) is lost if the host is lost.
- **The history dump currently loads QuestDB heavily** (536 % CPU, load average 14 on 8 cores) on the
  production host. The Binance collectors write to the same QuestDB. Rate-limit the dump and run it
  `nice`d.
- **Mirroring limits (U3)** may force the rowstore and thus faster growth towards the 3 TB cap.
- **The cTrader collector is in another repo** with Twisted. The asyncio/NATS bridge is the riskiest
  code change and is tagged architect.
- **TTL semantics (U5)** must be proven before P9. The backstop job covers idle tables either way.
