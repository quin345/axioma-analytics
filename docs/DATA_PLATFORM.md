# Data platform: target architecture

Status (2026-11-24): **the platform is built and in production.** The design was approved by the owner on
2026-11-21 (D1–D10, §11). The bus, the writers, the fabric shipper, the QuestDB 48 h retention and the
cTrader and Binance collectors on the bus run on this host (§14 has the live state and the phase table). The
2026-11-24 gate review is **not passed** (§14.2). The service-level current state is in
[SYSTEM_MAP.md](SYSTEM_MAP.md); this document holds the design, the measurements behind it and the owner
decisions. Sections written as a plan (§3, §10) describe the design; where production differs, §14 and the
"Status" notes in those sections say so.

**Owner decision 2026-11-23 (§13): cTrader market data comes only from account 48449283 via the bus; the
Eventstream / Eventhouse path is retired (P5 cut over without the es-forwarder, which was never installed;
P10 = retire).** Where this design still says Kusto/KQL is the warm-up, fallback or webapp layer, or names the
`es-forwarder`, §13 supersedes it.

**P0 verification (2026-11-21):** the findings for U1–U6 are in §9. Sections they changed: §0, §1, §3.1,
§3.2 (storage format: **clustered columnstore tables are not mirrored to OneLake**, so PK rowstore),
§3.3 (TTL semantics verified on 10.1), §6, §10, §11 (D2, D3, D7) and §12 (**the Fabric capacity is a
trial**).

## 0. Summary

1. **The single write is a local durable log on the host: NATS JetStream** (one container,
   127.0.0.1 only, file storage). Every collector publishes each source message once, as a versioned
   envelope. Two consumers fan it out (a third, the `es-forwarder` → Eventstream `dom_stream` → Eventhouse
   `dom_ctrader.agg_dom`, was designed but never installed; see §13):
   **the writers** (hot, local, sub-second) → QuestDB: the Rust `bn-qdb-writer` as `dataplane-bn-writer`
   (MD_BINANCE) and as `dataplane-ct-writer` (MD_CTRADER); the Python `qdb-writer` handles OPS only;
   **`fabric-shipper`** (micro-batches every 60 s, Arrow bulk copy) → Fabric SQL `axioma-research`.
2. **Live trading never waits on the WAN.** Today's cTrader path to Kusto lags 0.76–0.93 s at p50,
   2.3 s at p99 and up to 38 s at worst (measured). The local path lags about 0.12 s at p50 (measured
   for Binance → QuestDB today). A Fabric or WAN outage only delays the Fabric copy. JetStream buffers
   it on local disk for up to 72 h (the stream age limit; the byte limits are in §3.1).
3. **Fabric SQL `axioma-research` is the permanent research store** for every stream (`market.*`,
   `trading.*`, `bars.*`, `ops.*`). Writes are idempotent: a clustered primary key on the natural key
   `WITH (IGNORE_DUP_KEY = ON)` silently drops replays (verified). Tables are PK rowstore with
   `DATA_COMPRESSION = PAGE`: such tables are mirrored to OneLake Delta within about a minute, while
   clustered columnstore tables are **not mirrored at all** (verified in P0, U3). Eventstream has no
   SQL-database destination as far as I know (§3.2; not checkable read-only, the owner checks the
   editor), so the shipper writes directly. Measured throughput is 50–60 k rows/s against roughly
   1 k rows/s average needed.
4. **QuestDB keeps at most 48 h** (owner decision 2026-11-21; it was 24 h). **Live:** every table is
   `PARTITION BY HOUR TTL 47 HOURS` (verified 2026-11-24 on all 20 tables with `tables()`), so the age of
   the oldest data is always below 48 h, plus a wall-clock drop-partition backstop
   (`dataplane-qdb-retention.timer`, every 10 min; TTL semantics verified on QuestDB 10.1 in P0, U5).
   `ct_tick` and `ct_backfill_log` left QuestDB and are Fabric-only.
5. **Bots read QuestDB for slot closes.** They read raw `ct_depth` rows and bucket them with the
   bot's own `reference_rows()`, which has the same semantics as the KQL query by construction (§3.4). The
   KQL fallback described there no longer exists: Kusto is not read on any live path (§13). The intended gain is
   that `data.grace_s` drops from 2–3 s to about 0.5–1 s; entry delay is a measured cost (−0.42 bp/trade on
   ax1m). No bot is deployed at present (SYSTEM_MAP §5), so the QuestDB path is not exercised by a live bot.
6. **Event envelope v1** (§5) carries a dedup `key`, the producer run and sequence (for gap
   detection), and **three clocks on every event**: `ts_exch`, `ts_event` and `ts_recv`. Both cTrader
   collectors (Python and Rust) stamp `ts_recv` (D5).
7. **Eventhouse `dom_ctrader` is retired** (owner decision 2026-11-23, §13): it holds history only and
   receives no new rows. Deleting the Fabric Eventstream / Eventhouse items waits for an explicit owner OK (§11, §14.3).
8. **Migration: 10 phases** (§10), each one worker on one branch, each with a gate and a rollback.
   The bus makes every cut-over replayable. Their real status is in §14.1.

## 1. Measured facts (2026-11-21, this host)

These are the design-time measurements (before the bus, the Rust components and the 48 h retention). They are
the basis of the sizing and are not re-measured; current rates, lags and sizes are on the status page and in §14.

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
| Fabric SQL DB state | edition `FabricSQLDB`, compat 170, RCSI on, no partition functions, OneLake mirroring (change feed) active. At 03:55–03:57 the dump created schemas `archive`, `bars`, `market`, `meta`, `trading` (36 tables). Its 12 clustered columnstore tables (`market.ct_tick`, the six `market.bn_*` except `bn_collector_event`, five `archive.*`) are **not mirrored**; the 24 rowstore tables (PK, clustered or heap) are | catalog views, `sp_help_change_feed`, OneLake `Tables/` listing (P0, 04:17 UTC) |
| Fabric capacity *(P0)* | workspace `prod_axioma` on capacity `Trial-20261117T090705Z-…`, SKU **`FTL64` (Fabric trial)**, workspace `licensingMode: Trial`, Southeast Asia. The service principal also sees a `PP3` Premium-Per-User capacity, which hosts nothing here | Fabric REST `/capacities`, `/workspaces/{id}`; Power BI `/capacities` |
| Eventstream `dom_stream` live definition *(P0)* | `retentionTimeInDays` 1, `eventThroughputLevel` Low, `schemaMode` None. One source (custom endpoint, named `XAUUSDpro-acgmarkets` but carrying all three streams), two destinations: Eventhouse `dom_ctrader.agg_dom` (processed ingestion) **and an Activator (`My activator`)**. All nodes `Running` | Fabric REST `getDefinition`, `topology` |

**Fabric objects I created and dropped.** Schema `zz_design`, owned by `dbo` (`CREATE SCHEMA … AUTHORIZATION dbo` is required: the service principal cannot own a schema, error "Server identity is not configured"). Tables `bt_heap`, `bt_cci`, `bt_pk`, `stg`, `du_cci`, `du_pk`, with at most 300 k rows each. Everything was dropped in `finally` blocks and the absence of `zz_design` was verified afterwards. Nothing was written to QuestDB, Kusto or Eventstream.

## 2. Target state

```mermaid
flowchart LR
  subgraph Sources
    CT[cTrader Open API<br/>icmarketssc 48449283, 21643149 · acgmarkets 49208255]
    BN[Binance USD-M WS/REST<br/>BTCUSDT ETHUSDT XAUUSDT SOLUSDT]
    JRN[(bot journals<br/>SQLite, per instance)]
  end

  subgraph Host["VPS (single host)"]
    CTC[ctrader-collector@<br/>Rust ct-collector, depth + spot, ts_recv]
    BNC[binance-collector@<br/>Rust bn-collector]
    TWS[trade-warehouse sync<br/>cron 5 min, direct writes]
    BUS[[NATS JetStream<br/>MD_CTRADER 10 GB · MD_BINANCE 200 GiB · OPS · TR<br/>file store, 72 h (OPS, TR 7 d), dedup 2 min]]
    QW[bn-writer, ct-writer (Rust)<br/>qdb-writer (Python, OPS only)<br/>ack after 2xx]
    QDB[(QuestDB 10.1<br/>HOUR partitions, TTL 47 h<br/>ct_depth ct_spot bn_* at_* dp_*)]
    FS[fabric-shipper<br/>Arrow bulk copy, 60 s batches]
    BOT[autotrade bots<br/>none deployed now]
    WEB[webapp /status, terminal]
    EXP[export_flat → SQLite bars]
  end

  subgraph Fabric["Microsoft Fabric"]
    EH[(Eventhouse dom_ctrader<br/>agg_dom: history only, retired)]
    SQL[(Fabric SQL axioma-research<br/>market · trading · bars · archive · ops · meta)]
    OL[(OneLake Delta mirror<br/>Spark · Power BI · SQL endpoint)]
  end

  CT --> CTC --> BUS
  BN --> BNC --> BUS
  JRN --> TWS --> QDB
  TWS --> SQL
  BUS --> QW --> QDB
  BUS --> FS --> SQL --> OL
  QDB -->|slot close, ≤ 48 h| BOT
  QDB --> EXP
  QDB --> WEB
  SQL --> WEB
  SQL --> RES[research/]
  SQL --> SC[scorecard, reports]
```

Write once: each collector has exactly one output, the bus. Everything else is a consumer with its own
durable cursor and can be stopped, replayed or rebuilt independently. The diagram is the live shape (the
`es-forwarder` and the Eventstream hop of the original design were dropped, §13). The trade-warehouse sync
(`TWS`) currently writes QuestDB `at_*` and Fabric `trading.*` directly (cron every 5 min), not through the `TR`
stream, which is provisioned but empty (verified 2026-11-24: 0 messages).

## 3. Design questions

### 3.1 Event backbone: where is the single write?

| | (a) Eventstream / Event Hub for all collectors | (b) local broker, two or three consumers | (c) hybrid: dual-write from collectors |
|---|---|---|---|
| Hot-path latency | collector flush (0.25 s) + 72 ms RTT + Eventstream hop + a consumer back over the WAN + QuestDB. Expected ≥ 0.5–1 s p50 and several s p99 (the Kusto path measures 0.76–0.93 s p50, 2.3 s p99, 38 s max). **Not measured** for a custom-endpoint consumer | publish ≈ sub-ms + writer batch 50–100 ms + WAL apply. Expected p50 ≈ 0.1–0.15 s, p99 < 0.5 s (today's direct Binance path: 47–347 ms) | local leg as in (b) |
| WAN loss | **the hot store goes dark**: bots blind although the broker feed is local | only the Fabric copy is delayed; JetStream buffers | hot path fine; the Fabric leg needs its own buffer in every collector |
| Durability / replay | Eventstream retention 1 day, `eventThroughputLevel` Low (live definition, verified in P0); replay by consumer group | local file log, 72 h and a per-stream byte limit (§3.1 table), per-consumer cursors, replay by sequence or time; single disk, no replica | none locally; each collector must buffer |
| Backpressure when Fabric is down | the producer blocks or fails: today the cTrader collector **exits 1 on a failed send** (`main.py` `run_timer` errback) | the shipper stops acking; the log grows; collectors are unaffected | the collector must handle it, i.e. complexity in every collector |
| Cost / throughput | Binance adds ≈ 415 msg/s, ≈ 0.2 MB/s avg, ≈ 2 MB/s peak, ≈ 17 GB/day of JSON traffic billed as Eventstream CU (rate unknown); well inside "Low" throughput if Low ≈ 10 MB/s (verify) | zero Azure cost for the bus; Fabric cost = shipper inserts (SQL DB CU) + the existing cTrader Eventstream traffic | as (a) for Fabric |
| Ops on one VPS | nothing new locally | one container (~50–100 MB RAM), three small services | none new, but two sinks in two codebases (Twisted, asyncio) |
| Exactly-once | at-least-once + dedup in sinks | at-least-once + `Nats-Msg-Id` dedup (2 min window) + idempotent sinks | two independent writes can diverge (one succeeds, one fails), **not "written once"** |

**Recommendation: (b), with Eventstream kept as a downstream sink for cTrader (`es-forwarder`).** *Status: (b) is built and live; the Eventstream sink was dropped (§13), the `es-forwarder` code (`dataplane/es_forwarder.py`) stays in the repo as an unused tool.*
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
| `MD_CTRADER` | `md.ctrader.>` | file, s2, max_age 72 h, **max_bytes 10 GB**, discard old, dup window 2 min | live: `ct_writer` (Rust), `fabric_shipper`, and the idle `qdb_writer` (Python, kept for rollback; its pending count only grows, 2.95 M on 2026-11-24). `es_forwarder` was never installed |
| `MD_BINANCE` | `md.binance.>` | file, s2, max_age 72 h, **max_bytes 150 GB in code (`dataplane/streams.py`), 200 GiB live** (see below), discard old, dup window 2 min | live: `bn_writer` (Rust), `fabric_shipper`. No consumer is provisioned by code |
| `OPS` | `ops.>` (collector events, gaps, resyncs) | 7 d, 1 GB | `qdb_writer` (filter `ops.*.collector_event.>`), `fabric_shipper` |
| `TR` | `tr.>` (journal rows) | 7 d, 2 GB | `qdb_writer`, `fabric_shipper`; the stream is empty: the trade-warehouse sync writes QuestDB and Fabric directly |

**MD_BINANCE limit: code and live disagree.** `dataplane/streams.py` says 150 GB, `deploy/nats/nats-server.conf`
sets `max_file_store: 240GB` for the 213 GB of reserved stream limits, and the live stream was raised by hand to
**200 GiB** on 2026-11-24 (it was full and discarding the oldest). Read on 2026-11-24 from the monitor
(`curl -s '127.0.0.1:8222/jsz?streams=true&config=true'`): MD_BINANCE `max_bytes` 200 GiB, 72 h, **199.99999 GiB
used, 401.8 M messages: the byte limit, not the 72 h age, is what bounds the stream** (the oldest messages are
discarded on every publish), so the real replay window is shorter than 72 h. MD_CTRADER: 10 GiB limit, 4.75 GiB
used (72 h age governs). Running `python -m dataplane provision` would reset MD_BINANCE to 150 GB
(`streams.diff` compares `max_bytes`), so the code value must be raised before anyone provisions.

Consumers are pull-based with explicit ack and `max_ack_pending` sized for batches. A sink acks only
after its sink confirmed (QuestDB HTTP 2xx; Fabric commit). The Rust writers use `AckPolicy::All` (one ack per
batch) and own their durables (`bn_writer`, `ct_writer`: deliver new, created by the writer itself, not by
`provision`); the Rust `bn_writer` has a lag cap (more than 120 s or 2 M messages behind: skip to the stream end
and record a `dp_gap` row `src = lagskip:MD_BINANCE`), the `ct_writer` has none. Details:
`rust/bn-qdb-writer/README.md`.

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
| cTrader depth, real time | ~~Eventhouse `dom_ctrader.agg_dom` via `es-forwarder`~~ **superseded (§13)**: QuestDB `ct_depth` (≤ 48 h) + Fabric `market.ct_depth`; `agg_dom` is history only | the original rationale (KQL consumers keep working) no longer applies |
| Lakehouse | none new; OneLake gets the SQL DB mirror for free | avoids a third copy |

**Landing path for high-rate streams: the direct shipper.** It works as follows:

1. Pull up to N messages per subject group from JetStream and explode them into rows (the same row
   builders as `qdb-writer`, in a shared library).
2. Build a `pyarrow.Table` per target table and call `cursor.bulkcopy_arrow('market.<t>', tbl)`.
3. **Idempotency:** a clustered PK on the natural key `WITH (IGNORE_DUP_KEY = ON)` drops duplicates
   inside the bulk insert (verified: a 300 k-row replay left the count unchanged; in P0 the mirrored
   Delta table also received only the non-duplicate rows). Stage + anti-join (bulk copy into
   `stage.<t>`, then one transaction runs `INSERT … SELECT … WHERE NOT EXISTS` restricted to the
   batch's `ts` range, and clears the stage) is kept only as a fallback for a table that cannot have
   a PK. It is no longer needed for columnstore, because columnstore is not used (U3).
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

  *Corrections since this table was written:* the live `market.ct_depth` PK is `(account, symbol_id, ts,
  event_seq)` (agg_dom history reused `eventSeq` after restarts, so `IGNORE_DUP_KEY` on the three-column key
  would have dropped real events; `dataplane/rows/arrow.py` `SPECS`). `bn_depth_update` and `bn_book_l2` are no
  longer produced (2026-11-21, see the box in §4); `bn_book_l5` and `bn_depth_snapshot` (top 5 levels) replace them.
- **Storage format *(P0, U3)*:** PK rowstore, `PRIMARY KEY CLUSTERED (…) WITH (IGNORE_DUP_KEY = ON,
  DATA_COMPRESSION = PAGE)`, for **every** table including `bn_depth_update` and `bn_book_ticker`.
  Measured ≈ 48 B/row for depth. Clustered columnstore is ruled out: the engine's own eligibility
  function `sys.fn_change_feed_validate_tables_eligibility` contains rule 32, *"Tables with clustered
  columnstore indexes are not supported for mirroring"* (error 35353), and the P0 test confirmed it
  (a CCI table stayed `is_replicated = 0` with no Delta folder, while PK `IGNORE_DUP_KEY` tables
  mirrored within about a minute). Heaps and PK-less tables do mirror (the dump's `bars.*` heaps are
  replicated). A rowstore PK plus a **nonclustered** columnstore index also mirrors (verified), but
  stores both copies, so it is not worth it for append-only tick data. Other mirroring rules that
  affect our schemas: no `datetime2(7)`/`datetimeoffset(7)`/`time(7)` in the PK or clustered index (a
  feature switch can block them; we use `datetime2(6)`), no computed columns in the PK, and
  `text`/`ntext`/`image` (and, depending on feature switches, `xml`, `sql_variant` and CLR types)
  columns are silently left out of the mirror. `(n)varchar(max)` is not on that list.
- **Volume:** ≈ 32 M depth rows/day, 28 M book_ticker rows/day, ≈ 1.3 M l2 rows/day, ≈ 0.6 M cTrader
  events/day. That is ≈ 3.3 GB/day as PK rowstore, ≈ 2.5 years to the 3 TB cap. The OneLake Delta
  mirror is a second, compressed parquet copy in OneLake (not counted against the SQL DB cap).
- **Partitioning:** none at first (no partition functions exist; PK order on `ts` within symbol gives
  range seeks). Revisit at more than about 1 TB.
- **Retention:** none (permanent).

**Existing Eventhouse and Kusto consumers (design; not built, see §13).** The `es-forwarder` would re-publish the exact JSON body the
collector sends today (same partition key `<account>-<symbolId>`, same endpoint). `agg_dom` and its
consumers (bots, export_flat, webapp, trade_warehouse quotes, research) therefore see no change at
cut-over. The forwarder adds one local hop, expected < 50 ms. They are then repointed one by one
(§3.5). The one-off history copy of `agg_dom` into `market.ct_depth` (2026-11-05 →) is part of
phase P5, because the dump contract does not include it.

### 3.3 QuestDB: 48 h maximum

_Status: live. Every QuestDB table is `HOUR`-partitioned with `TTL 47 HOURS` (20 tables checked 2026-11-24), the backstop timer runs every 10 minutes, and `ct_tick` / `ct_backfill_log` are gone from QuestDB. The horizon was 24 h (`TTL 23 HOURS`) until the owner decision of 2026-11-21 (D8) made it 48 h (`TTL 47 HOURS`). The
verification below was done with a 23 h TTL; the semantics are the same for any TTL. The single source of truth in
code is `dataplane/p9.py` `QDB_RETENTION_HOURS = 48` (`TTL_H = 47`, `KEEP_H = 47`)._

**Semantics (QuestDB TTL, verified on 10.1.0 in a scratch container in P0, U5):**

- TTL drops **whole partitions** whose end is at or before `reference − TTL`, where
  **`reference = min(max(ts) in the table, wall clock)`**. Tested: 30 h of rows in one commit with
  TTL 23 h kept exactly 24 HOUR partitions (oldest row 23 h 10 min older than the newest); old data
  (max 2026-11-01) was judged against its own max, not against the clock; a row stamped +48 h or
  +10 h in the future did **not** evict anything beyond `now − 23 h` (so future-stamped rows cannot
  wipe the table).
- Eviction runs **only when a commit is applied** (in the same WAL apply). Tested: partitions that
  became evictable at 05:00 were still there at 05:02 and again at 07:54 (almost 3 h without
  writes) and went away with the next single-row insert. A table that receives no writes (for
  example `at_*` over a weekend) keeps its old partitions.
- The TTL must be a whole multiple of the partition unit: `PARTITION BY DAY TTL 47 HOURS` and
  `SET TTL 47 HOURS` on a DAY table fail with "TTL value must be an integer multiple of the partition
  size". Units are HOUR(S)/DAY(S)/WEEK(S)/MONTH(S)/YEAR(S) (`H`, `D`, … shorthand accepted, minutes
  rejected). With `PARTITION BY DAY` a "48 h" TTL keeps up to about 72 h.
- `ALTER TABLE t SET TTL 47 HOURS` works on existing WAL tables; `SET TTL 0 HOURS` disables it
  (`SET TTL 0` without a unit is a syntax error). `tables()` exposes `ttlValue`, `ttlUnit`.
- **DEDUP + TTL:** a replay of the same keys updates rows in place (UPSERT; counts unchanged) and
  replayed rows older than the TTL window are accepted by the commit and evicted in the same apply.
  A late row older than `reference − TTL` is therefore **silently dropped**, not rejected.
- `ALTER TABLE t DROP PARTITION WHERE ts < X` on a WAL table compares X with the **partition start**:
  it drops every partition that starts before X, including the partition that contains X (rows newer
  than X in it are dropped too). With X = `now − 48 h` the backstop therefore removes rows aged
  47–48 h in that boundary hour.

**Recommendation:**

- `PARTITION BY HOUR TTL 47 HOURS WAL` on every table. The oldest retained partition starts after
  `max_ts − 48 h`, so no row is ever older than 48 h relative to the newest row. `TTL 48 HOURS` would
  allow 48–49 h; that is decision D8.
- **Wall-clock backstop:** a 10-minute job (`qdb-retention`) runs
  `ALTER TABLE t DROP PARTITION WHERE ts < dateadd('h', -48, now())` on every table. This enforces 48 h
  on idle tables, which the TTL does not touch (verified). It drops the whole boundary hour (see
  above), so on an idle table the oldest row is 47–48 h old after the job runs. Future-stamped rows
  need no backstop (the TTL reference is capped at the wall clock) but are still rejected by
  envelope validation (§3.6).

Syntax (verified on 10.1.0): `CREATE TABLE … TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL DEDUP UPSERT KEYS(…)`.
On existing tables: `ALTER TABLE t SET TTL 47 HOURS` (`python -m dataplane.qdb_retention --set-ttl [--dry-run]` does it for every hot table). The partition unit cannot be changed with ALTER,
so every table is recreated.

**Table migration (per table, zero loss because the bus replays):**

1. Pause the `qdb_writer` consumer. The bus buffers; collectors are unaffected.
2. `RENAME TABLE t TO t_old`.
3. `CREATE TABLE t (…) … PARTITION BY HOUR TTL 47 HOURS WAL DEDUP UPSERT KEYS(…)`.
4. `INSERT INTO t SELECT * FROM t_old WHERE ts >= dateadd('h', -48, now())` (rows older than the TTL
   window relative to `min(max(ts), now)` are evicted in the same commit, as intended).
5. Resume the consumer. It redelivers from its cursor, and DEDUP absorbs the overlap.
6. Verify the counts per hour (`t` vs `t_old`, last 48 h), then `DROP TABLE t_old`. Fabric holds the history.

For bot-critical tables (`ct_depth`), do this only while the bots are on the KQL source or the market is closed.

| Table | Hot (QuestDB) | Note |
|---|---|---|
| `bn_*` (6 live tables: `bn_book_ticker`, `bn_agg_trade`, `bn_book_l5`, `bn_depth_snapshot`, `bn_mark_price`, `bn_collector_event`) | HOUR + TTL 47 h | `bn_collector_event` keeps its name (the rename to `ops_collector_event` was not done; dedup key `ts, symbol, kind`) |
| `ct_depth`, `ct_spot` | HOUR + TTL 47 h | from the bus |
| `dp_gap`, `dp_visibility`, `dp_writer_event` | HOUR + TTL 47 h | writer metrics |
| `at_*` (9 tables) | HOUR + TTL 47 h | execution monitoring of the last two days only; scorecard → Fabric |
| `ct_tick`, `ct_backfill_log` | **dropped** from QuestDB | Fabric-only (`market.ct_tick`, `meta.ct_backfill_log`) |

**Ordering constraint (gate for P9; P9 is done, §14.1; the conditions below were the plan):**

- (1) the dump's per-day row-count and checksum verification in `meta.load_log` passes for every table and day;
- (2) the fan-out to Fabric has been live ≥ 7 days with zero missing hours (§8 check);
- (3) every reader of data older than 48 h has been repointed: scorecard, research loaders incl.
  `binance_wide/live.py` and `ctick.py`, backfill, export_flat backfill, bot warm-up.

The live `bn_*` data since 2026-11-21 is **input to the sealed Binance confirmation (2027-01-08)**. It
must be in Fabric and verified before any TTL.

### 3.4 Live trading on QuestDB

*Status: built (`qdb_source.py`, `[data] source = "questdb"`, `[signal]` per symbol) and merged. The KQL fallback and
warm-up parts below are obsolete (§13: Kusto is not read). The parity proofs described under "Parity" did not
establish what they were meant to (§14.2): no bot is deployed now.*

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
- **Warm-up > 46 h stays on KQL** (none today; ax1h `history_minutes` = 30 bars × 60 + 240 = 34 h; ax30m 22 h;
  `timeframe.py:102`). The source becomes "KQL for history, QuestDB for slots". If Eventhouse is ever
  retired (D4), warm-up moves to Fabric SQL `market.ct_depth` with the same raw-row query.
- **Fallback:** `fallback = "kql"`. If QuestDB is unreachable or the watermark is stale at `deadline_s`,
  fetch the slot from KQL. Journal the source per slot (`Bucket.source` already exists).
- **Latency gain:** `data.grace_s` 2 s (1m) and 3 s (5m) → about 0.5–1 s after 1 week of observed
  QuestDB lag p99. Entry-delay cost on ax1m is −0.42 bp/trade (SYSTEM_MAP §9), so roughly 1.5–2.5 s
  earlier decisions are worth measuring, not assuming.
- **First use (2026-11-21, instance `ax5m-bn`).** `ctrader_autotrade/autotrade/qdb_binance_source.py` is the first
  bot source on QuestDB, for Binance `bn_book_ticker` (a new signal feed, not a replacement for `ct_depth`).
  The reusable parts for P6 are:
  - the source interface: `fetch()` returns `KqlFetch` plus `data_start_ms`, and the runner's pull path with gate
    prefix `qdb_`;
  - the HTTP `/exec` reader;
  - hour-chunked warm-up;
  - the `data_start_ms` cut so bars never use a VAP window truncated by the TTL;
  - `autotrade data-check` (`--verify`; `--compare-kql` compares features against KQL on the same slots).

  It also deviates from this section in one place, for a measured reason. The bins are computed in QuestDB
  (`count()`, `max(update_id)` per `timestamp_floor('10s')`, joined back to that row), because raw transfer at
  about 700 rows/s is too large for a 16.5 h warm-up. This is still exact: it uses the feed's own sequence, not
  `last()`, and `reference_rows` is the test oracle. For `ct_depth` (about 3 rows/s per stream) the raw-row plan
  above still holds.
- **Parity:**
  - (i) New read-only CLI `autotrade qdb-check --verify --against-kql`: for the last N hours, buckets
    from both sources must match exactly (best_bid, best_ask, events) for every closed slot, and
    `eventId` sets must be equal. ≥ 3 trading days, 100 %.
  - (ii) Shadow: each bot journals `kql` and `questdb` buckets side by side for 1 week, and `parity.py`
    on the journal shows no change in drift.
  - (iii) Cut over ax1m first, then ax5m, then the rest. Each restart happens when flat.

### 3.5 Other consumers

*Status: P7a/b/d are live as described (the sync writes QuestDB and Fabric directly, not through `tr.*`). The
Kusto columns below are the starting point; Kusto readers that remain are listed in §13 and §14.3.*

| Consumer | Today | Target | First-class store |
|---|---|---|---|
| `webapp/export_flat.py` (bars to SQLite) | Kusto `agg_dom` | live: QuestDB `ct_depth` (2 slots + 240 min VAP < 47 h); backfill: Fabric `market.ct_depth`; writes SQLite (webapp) **and** Fabric `bars.metrics_<tf>` | QuestDB (live) / Fabric (history) |
| `webapp/queries.py`, terminal, `/status` KQL section | Kusto | ≤ 47 h ranges from QuestDB; longer from Eventhouse (or Fabric after D4) | QuestDB |
| `tools/trade_warehouse sync` (journals → `at_*`) | QuestDB, 5-min cron | keep the journal as source of truth (bots unchanged); sync publishes rows to `tr.*` → `qdb-writer` (`at_*`, 48 h) + shipper (`trading.*`) | Fabric |
| `trade_warehouse scorecard` (Monday, 1 week) | QuestDB `at_*` | Fabric `trading.*` (must move before TTL) | Fabric |
| `trade_warehouse/quotes.py` | Kusto `agg_dom` | QuestDB when ≤ 47 h, else Fabric | Fabric |
| `tools/ctrader_backfill` | QuestDB `ct_tick` | Fabric `market.ct_tick` by Arrow bulk copy into a PK `IGNORE_DUP_KEY` table; with `ct_spot` live (D6) the daily top-up becomes a reconciliation check | Fabric |
| `research/leadlag/kusto.py`, `questdb.py`, `binance_wide/ctick.py`, `binance_wide/live.py`, `binance1m/cfd.py` | Kusto / QuestDB | one `research/common/fabric.py` loader (parquet cache unchanged); **the sealed confirmation needs a loader-equivalence test and a deviation note** | Fabric |
| Grafana (Infinity → QuestDB) | QuestDB | unchanged, 48 h dashboards only | QuestDB |

### 3.6 Failure modes

| Failure | Effect | Handling | Alert |
|---|---|---|---|
| Fabric SQL down or throttled | Fabric copy delayed | shipper retries with backoff, no ack; JetStream buffers up to 72 h or the stream's byte limit, whichever comes first (MD_BINANCE is at its 200 GiB limit, so its buffer is less than 72 h: §3.1) | shipper lag > 15 min warn, > 2 h crit |
| WAN loss | Fabric and Eventhouse delayed; **bots keep trading on QuestDB**; KQL fallback unavailable | as above; es-forwarder catches up in order per partition | as above + forwarder lag |
| Eventstream down | `agg_dom` delayed | forwarder retries; JetStream holds it | forwarder lag |
| JetStream down | collectors cannot publish | collector buffers in memory (bounded, like the Binance sink's 2 M rows), exits 1 after N s, systemd restarts; JetStream as `restart: always` container | bus unreachable = crit |
| QuestDB restart or WAL suspended | hot store stale; bots see stale slots (the KQL fallback no longer exists, §13) | `qdb_writer` stops acking and resumes from its cursor; DEDUP absorbs replays; `wal_tables().suspended` monitored | table freshness > 5 s crit (open market) |
| Backlog limit reached | **oldest unshipped events discarded** (Fabric gap; QuestDB unaffected; MD_BINANCE was at its limit and discarding the oldest on 2026-11-24, per SYSTEM_MAP; whether any unshipped message was lost then is unverified, §14.2) | alert at 50 % of `max_bytes`; gap repair from Binance REST is impossible, from cTrader only via the tick API (`ct_tick`) | bytes > 50 % warn, > 80 % crit |
| Host disk | everything | JetStream file store capped at 240 GB (on-disk use about one fifth of the logical limits, s2) + QuestDB (48 h + WAL) vs the disk's free space (522 GB free at design time; not re-measured) | disk < 20 % free warn |
| Host lost | unshipped tail lost (normally ≤ the 1–5 min batch) | accepted; single host by design | — |
| Duplicate or replayed events | none visible | `Nats-Msg-Id` (2 min) + QuestDB DEDUP + Fabric PK `IGNORE_DUP_KEY` / anti-join; Eventhouse: duplicates possible, dedup at query by `eventId` | — |
| Bad timestamps (1 379 null or 1970 rows seen in `agg_dom`) | broken partitions | envelope validation: `ts_recv` mandatory; out-of-range `ts_exch` → `ops.reject` subject, not dropped silently | reject count > 0 warn |

*The Eventstream, forwarder and KQL-fallback rows above describe the original design; with Eventhouse retired
(§13) they no longer apply.*

**Status page (`webapp/status.py`) additions:**

- **bus** (per stream bytes and msgs, per-consumer `num_pending`, oldest unacked age);
- **questdb** (up, per-table `now − max(ts)`, `wal_tables()` suspended / `errorMessage`, oldest
  partition age ≤ 48 h);
- **fabric** (`meta.ship_offset` age per table, last error, Fabric `max(ts)` per table);
- **eventstream** (forwarder lag; existing KQL section unchanged);
- **disk** (/ and the JetStream dir).

### 3.7 Code layout and naming

- Package `dataplane/` in this repo, as built: `envelope.py`, `schemas/`, `rows/` (event → table rows, shared
  by the Python writer and the shipper; the Rust writer reimplements them byte-for-byte), `publisher.py`,
  `consumer.py`, `streams.py`, `qdb_writer.py`, `fabric_shipper.py`, `p9.py`, `qdb_retention.py`,
  `qdb_recreate.py`, the `check_p*.py` gate tools and `es_forwarder.py` (unused). The file list is in
  `dataplane/README.md`.
- Rust crates (standalone, under `rust/`): `bn-collector` (Binance), `ct-collector` (cTrader), `bn-qdb-writer`
  (the QuestDB writer for both streams). They replace the Python collectors and the Python writer's market-data
  work in production; the Python code is kept as the rollback path.
- The Python cTrader collector (`ctrader_collector/` in this repo, vendored from `/root/data-mining-project`)
  has a `BusSink` for `SINK=bus`; the Rust `ct-collector` is bus-only (it exits 78 for any other sink).
- Subjects: `md.<venue>.<kind>.<instrument>`. Examples: `md.ctrader.depth.icmarketssc.48664595.41`,
  `md.ctrader.spot.acgmarkets.49208255.136`, `md.binance.book_ticker.XAUUSDT`,
  `md.binance.depth_update.XAUUSDT`, `ops.binance.collector_event.XAUUSDT`, `tr.ax1m.fill`.
- QuestDB tables: `<venue>_<kind>` (`ct_depth`, `ct_spot`, `bn_*` unchanged, `at_*` unchanged,
  `ops_collector_event`).
- Fabric tables: `<schema>.<same name>`. Shipper bookkeeping lives in `meta.*`; staging in `stage.*`.
- Columns: snake_case; times `ts*` as UTC microseconds (`datetime2(6)` in SQL, `TIMESTAMP` in QuestDB).

## 4. Stream and table map

| Stream (subject) | Producer | Hot store (QuestDB, ≤ 48 h) | Permanent store (Fabric) | Consumers |
|---|---|---|---|---|
| `md.ctrader.depth.*` | ctrader-collector@ | `ct_depth` (agg fields + `bids`/`asks` as JSON varchar, `ts_recv`) | `market.ct_depth` (Eventhouse `agg_dom` is history only, §13) | bots (slots), export_flat, webapp, quotes, research |
| `md.ctrader.spot.*` (new, D6) | ctrader-collector@ | `ct_spot` (bid, ask, `ts`, `ts_recv`) | `market.ct_spot` | research, reconciliation with `ct_tick` |
| (history) | ctrader_backfill (cron) | — | `market.ct_tick`, `meta.ct_backfill_log` | research |
| `md.binance.book_ticker.*` | binance-collector@ (Rust `bn-collector`) | `bn_book_ticker` | `market.bn_book_ticker` | research, live features |
| `md.binance.depth_update.*` (one msg per diff) | binance-collector@ | `bn_depth_update` (one row per level) | `market.bn_depth_update` | research |
| `md.binance.depth_snapshot.*` | binance-collector@ | `bn_depth_snapshot` | `market.bn_depth_snapshot` | research, book rebuild |
| `md.binance.book_l2.*` (derived **in the collector**, decision of P3: see below) | binance-collector@ | `bn_book_l2` | `market.bn_book_l2` | research, live features |
| `md.binance.agg_trade.*` | binance-collector@ | `bn_agg_trade` | `market.bn_agg_trade` | research |
| `md.binance.mark_price.*` | binance-collector@ | `bn_mark_price` | `market.bn_mark_price` | research |
| `ops.*.collector_event.*` | the Binance collectors (the cTrader collectors publish no OPS events) | `bn_collector_event` | `market.bn_collector_event` (heap, anti-join insert; `dataplane/fabric_shipper.py` `HEAP_KEYS`) | status page, gap audits |
| (batch, not `tr.*`) | trade-warehouse sync (from journals, cron 5 min) | `at_*` | `trading.at_*` | execution monitoring (hot), scorecard, reports (Fabric) |
| (batch) | export_flat | — (SQLite `metrics_*` for the webapp) | `bars.metrics_<tf>` | research, webapp |
| (batch) | dump / archive fetchers | — | `archive.*` | research |

> **Superseded 2026-11-21:** the market-data shape is now top 5 levels + trades. `binance.depth_update` is no longer
> produced and `binance.book_l2` became `binance.book_l5` (5 levels, `bn_book_l5`, emitted only when the top 5 change,
> `bid_qty_sum_5`/`ask_qty_sum_5`); `bn_depth_snapshot` keeps the top 5 levels. Rows of this section that name the old
> types are history. See `dataplane/README.md` and `binance_collector/SCHEMA.md`.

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
| QuestDB rows | ≈ 750/s | ≈ 12 k/s | ≈ 65 M rows, ≈ 6–7 GB; **48 h cap ⇒ ≈ 14 GB steady** (today 17 GB and +6 GB/day) |
| Fabric rows | ≈ 750/s | batched | ≈ 65 M rows; ≈ 3.3 GB (PK rowstore PAGE; columnstore ruled out by U3) + the OneLake Delta mirror |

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

P0 ran on 2026-11-21, 04:10–07:57 UTC (paused 05:05–07:50), read-only on production except for one
scratch schema `zz_p0` in the SQL database (dropped at 07:54; OneLake keeps an empty `Tables/zz_p0`
folder, as it does for the earlier `zz_design`) and a scratch QuestDB container (removed). Status: **verified**, **partly verified** (the rest needs the owner in the
Fabric UI), or **open**.

| # | Unknown | Status | Finding (P0, 2026-11-21) | Left for the owner |
|---|---|---|---|---|
| U1 | Eventstream destination list (SQL DB?) and current throughput level / retention | partly verified | Live definition (`getDefinition`, `topology`): retention **1 day**, `eventThroughputLevel` **Low**, `schemaMode` None; source: one custom endpoint (named `XAUUSDpro-acgmarkets`, carries all streams); destinations: Eventhouse `dom_ctrader.agg_dom` (processed ingestion) **and Activator `My activator`**, all `Running`. The repo copy `/root/data-mining-project/fabric/dom_stream.Eventstream/eventstream.json` is **stale**: its Eventhouse destination is still `dom_stream_raw` with an empty schema, and its Activator id differs. The properties file matches. The REST API cannot list the destination *types* the editor offers, so "SQL database destination?" cannot be answered read-only | Eventstream editor → *Add destination*: is "SQL database" offered? Does any Activator rule use `dom_stream`? If not, remove that destination (CU). Re-export the definition into the repo |
| U2 | Fabric capacity SKU and CU headroom; CU cost of continuous SQL DB inserts and Eventstream traffic | partly verified | Workspace `prod_axioma` runs on capacity `Trial-20261117T090705Z-…`, **SKU `FTL64` = Fabric trial** (F64 size), `licensingMode: Trial`, region Southeast Asia, state Active. The service principal can list capacities but cannot read utilisation (that is only in the Capacity Metrics app). See §12 for the trial-end risk | Trial end date (Fabric → *Account manager* → trial days left) and whether it can be extended; buy an F SKU and reassign `prod_axioma` before the trial ends; Capacity Metrics app: CU % of Eventhouse, Eventstream, SQL DB (the dump now, the shipper later), to size the paid SKU |
| U3 | OneLake mirroring of columnstore tables, of PK-less tables and of `IGNORE_DUP_KEY` PKs | **verified** | **Clustered columnstore: not mirrored.** The engine's eligibility function `sys.fn_change_feed_validate_tables_eligibility` has rule 32 *"Tables with clustered columnstore indexes are not supported for mirroring"* (error 35353). Test in `zz_p0`: the CCI table stayed `is_replicated = 0`, had no change-feed entry and no OneLake folder after 3.5 h. **PK `IGNORE_DUP_KEY` + PAGE: mirrored.** Insert at 04:18:32, change-feed snapshot 04:19:16, Delta files in `Tables/zz_p0/<t>` at 04:19:44; a second batch with 2 500 duplicates and 2 500 new rows (04:20:39) landed in Delta at 04:21:00 as exactly +2 500 rows (SQL count 7 500 = Delta 5 000 + 2 500). **PK rowstore + nonclustered columnstore: mirrored** (same result). **PK-less heaps: mirrored** (the dump's `bars.*` heaps are replicated). Existing tables: all 24 rowstore tables of the dump are replicated; its 12 CCI tables (`market.ct_tick` 202 M rows, `market.bn_book_ticker`, `bn_depth_update`, `bn_agg_trade`, `bn_book_l2`, `bn_depth_snapshot`, `bn_mark_price`, `archive.binance_aggtrades`, `binance_bookdepth`, `binance_klines`, `kusto_agg_dom_acgmarkets_136`, `kusto_agg_dom_icmarketssc_41`) are **not**. Consequence: D3 resolves to PK rowstore; the dump's CCI tables need rebuilding (§10 P1). The SP lacks `ALTER ANY EXTERNAL MIRROR`, so the eligibility function returns no rows for it; the rule was read from the function's definition | none |
| U4 | Latency of an Eventstream custom-endpoint consumer (only relevant if option (a) is reconsidered) | open (skipped) | Not measured; only relevant if option (a) comes back | — |
| U5 | QuestDB 10.1 TTL syntax, multiple-of-partition rule, eviction trigger without writes, interplay with DEDUP | **verified** | See §3.3 (tested in a scratch `questdb/questdb:10.1.0` container on other ports and a temporary data dir) | none |
| U6 | Where live Binance data before 2026-11-20 14:32 went | **verified: nothing was lost** | No Binance futures collector existed before then. The QuestDB data dir was created 2026-11-20 14:28:06 and the container 14:28:14 (`docker inspect`: never restarted). The first `bn_*` rows (14:32:49, XAUUSDT `start` event) come from a manual run; the systemd unit file appeared at 14:34:40 and first started at 14:34:42. XAGUSDT, PAXGUSDT and XAUTUSDT started at 21:49:45–47, which matches their first rows. The collector code was committed at 15:16 the same day (`450b722`). The retired OpenClaw Binance spot pipeline was unrelated; it and OpenClaw were removed on 2026-11-21. | done (2026-11-21) |
| U7 | Dump status: no `market`/`trading`/… schemas existed at 03:5x UTC | partly answered | The schemas and 36 tables exist since 03:55–03:57; at 04:17 `market.ct_tick` held 202.3 M rows, `bn_depth_update` 18.0 M, `bn_book_ticker` 15.9 M | dump worker report |
| U8 | Whether the bot's `parity.py` plus `qdb-check` is sufficient for the owner as the feature-identity proof | open | — (and see §14.2: `qdb-check` reads the execution account, so it does not currently prove parity for the signal account) | owner |

Still open from this table on 2026-11-24: U1 (Eventstream editor checks) and U2 (trial end date, CU headroom) need the owner in the Fabric UI; U4 was skipped; U8 is open.

## 10. Migration plan

Each phase is one worker, one branch, independently revertible. Tiers: scout (lookup), implementer
(clear spec), architect (ambiguous or risky). The Work / Gate / Rollback columns are the plan as approved;
the real status of each phase is in §14.1.

| Phase | Work | Tier | Gate to pass | Rollback | Owner decision? |
|---|---|---|---|---|---|
| **P0** Verify | U1, U2, U3 (on a real table), U5 (scratch QuestDB container), U6 | scout (U1, U2, U6), architect (U3, U5) | findings written into this doc: **done 2026-11-21 (§9)**; left for the owner in the Fabric UI: U1 destination list, U2 CU headroom and trial end | — | none |
| **P1** History in Fabric | the running dump: `ct_tick`, `bn_*`, `at_*`, `metrics_*`, archive → Fabric with per-day count and checksum in `meta.load_log`. **U3 consequence:** the dump created its 12 large tables as clustered columnstore, which are not mirrored to OneLake; they must be rebuilt as PK rowstore `IGNORE_DUP_KEY` + PAGE (new table, batched `INSERT … SELECT`, swap by rename; `market.ct_tick` already holds 202 M rows, ≈ 10 GB as rowstore) | implementer (running) | 100 % of table-days verified; every `market.*`/`archive.*` table `is_replicated = 1` | drop the Fabric tables | D3 (resolved by U3) |
| **P2** Bus + library | JetStream container (127.0.0.1, file store, limits §3.1), `dataplane/` envelope, schemas, row builders, tests; soak at 10 k msg/s synthetic; restart survival | implementer | soak passes; no service touched. **Status 2026-11-21: PASSED** merged to main; `nats:2.15.2` container running on 127.0.0.1, streams provisioned, 10 k msg/s x 120 s soak with 0 loss and p99 177 ms, restart test with 0 loss (see `dataplane/README.md`, CHANGELOG) | `docker rm`; delete package | **D1** (approved 2026-11-21) |
| **P3** Binance via bus | collector `SINK=bus` (single write); `qdb-writer` → shadow tables `bn_*_v2` for 48 h while the collector **temporarily** also writes directly; then the collector goes bus-only and the writer targets `bn_*` | implementer. **Status:** merged and cut over 2026-11-21 18:13 (gate passed 17:52–18:11); since 2026-11-23 the Rust `bn-collector` and `bn-qdb-writer` do this work (§14.1) | per-minute counts equal; key sets equal; visibility p99 < 500 ms; collector restart and writer restart both lose nothing | `SINK=questdb` env and restart (one line) | none |
| **P4** Fabric shipper | `fabric-shipper` for `bn_*` + ops → `market.*` (Arrow bulk copy into PK rowstore `IGNORE_DUP_KEY` tables; D3 resolved by U3), `meta.ship_offset` | implementer (+ architect review of the idempotency) | 3 days of hourly counts equal to QuestDB; 2 h forced stop catches up | stop the service; the bus retains | **D2, D3** |
| **P5** cTrader via bus | `BusSink` in the collector (other repo) + `ts_recv` (D5) + optional spot stream (D6); `es-forwarder` → existing Eventstream; `qdb-writer` → `ct_depth`; shipper → `market.ct_depth`; one-off `agg_dom` history → `market.ct_depth` | architect (Twisted + asyncio bridge) then implementer | `agg_dom` per-stream, per-minute counts and `eventId` sets unchanged over 48 h; Kusto lag p50 within +50 ms; `ct_depth` key set equals `agg_dom` | collector env back to the Event Hub sink; restart when the market is closed | **D5, D6**. **Outcome 2026-11-23 (§13):** gate moot; cut over to bus-only (48449283), forwarder never installed |
| **P6** Bots on QuestDB | `qdb_source.py`, `qdb-check --verify --against-kql`, fallback, shadow journaling; ax1m → ax5m → rest; then lower `data.grace_s` | architect (gating, timing) + implementer | 100 % bucket parity ≥ 3 trading days; `parity.py` drift unchanged; no rise in skipped slots or `kql_error`; one week before lowering grace | `source = "kql"` and restart when flat | none (deploy approval only) |
| **P7a** Trading data | trade_warehouse sync → `tr.*` (→ `at_*` + `trading.*`); scorecard → Fabric | implementer | Monday scorecard identical from Fabric vs QuestDB on the same week | revert the branch | none |
| **P7b** Backfill | ctrader_backfill → `market.ct_tick` | implementer | a re-run of 7 days produces zero new rows | revert | none |
| **P7c** Research loaders | `research/common/fabric.py`; repoint `leadlag`, `binance_wide` (incl. `live.py`, `ctick.py`), `binance1m` | implementer | loader output byte-identical on fixed windows; deviation note for the sealed confirmation | revert | **D10** |
| **P7d** Bars and webapp | export_flat live from QuestDB, backfill from Fabric, dual sink SQLite + `bars.*`; webapp ≤ 47 h ranges from QuestDB | implementer | a re-export of 1 day matches the current SQLite rows exactly | revert; cron unchanged | none |
| **P8** Status and alerts | §3.6 sections in `webapp/status.py` (can start after P2, grows each phase) | implementer | status shows every check green or red with a correct reason | revert | none |
| **P9** QuestDB 48 h (24 h until 2026-11-21) | `qdb-retention` job; recreate every table `HOUR TTL 47 HOURS` (§3.3); drop `ct_tick` and `ct_backfill_log` | architect (ordering) + implementer | P1 verified; P4 + P5 live ≥ 7 days with zero gaps; all of P7 merged; then: oldest partition < 24 h, bots fine for 1 week | history is in Fabric; recreate the old shape and re-import ≤ 24 h from the bus | **D8** |
| **P10** Eventhouse future | keep as the real-time KQL layer, or retire (warm-up and webapp to Fabric/QuestDB, stop the forwarder) | architect | 30 days of `market.ct_depth` ≡ `agg_dom` | keep the forwarder | **D4**. **Outcome 2026-11-23 (§13): retire**; every `agg_dom` row is in `market.ct_depth` (verified), deleting the Fabric items needs a final owner OK |

Dependencies: P0 and P1 in parallel; P2 → P3 → P4; P5 after P2 (parallel to P3 and P4, but the
shipper part after P4); P6 after P5; P7a–d after P4 (P7d also after P5), in parallel; P8 from P2 on;
P9 last; P10 any time after P9.

## 11. Owner decisions

All of D1–D10 were approved by the owner on 2026-11-21 (D1: local NATS JetStream on this host). The last column marks what is decided and in place and what is still open. Other open owner decisions are in §14.3.

| # | Decision | Options | Recommendation | Status 2026-11-24 |
|---|---|---|---|---|
| D1 | Local bus on the production host | NATS JetStream (container) / Redpanda / none (Eventstream as single write) | **NATS JetStream**: smallest footprint, dedup, disk backlog | **Decided, in place** (NATS 2.15.2, 127.0.0.1) |
| D2 | Fabric shipping cadence and CU budget | 1 min / 5 min / hourly (hourly may let the SQL DB auto-pause; to verify) | **60 s** to start; review CU after 1 week; fall back to 5–15 min if CU is material. *(P0)* The capacity is a trial (`FTL64`), so today's CU use is free and says little about the paid SKU; measure CU in the Capacity Metrics app before choosing the paid SKU | **Decided: 60 s, live.** **Open:** the CU review (needs the Capacity Metrics app; trial capacity) |
| D3 | Storage format of `bn_depth_update` and `bn_book_ticker` in SQL DB | columnstore (≈ 21 B/row, ≈ 1.7 GB/day total, mirroring TBD) / PK rowstore PAGE (≈ 48 B/row, ≈ 3.3 GB/day, 3 TB in ≈ 2.5 years) / raw depth diffs to a Lakehouse instead | **columnstore if U3 shows it mirrors; otherwise PK rowstore** and revisit at 1 TB. **U3 outcome (P0): clustered columnstore does not mirror, so PK rowstore PAGE for every table, including the dump's tables** | **Decided / resolved by U3:** PK rowstore PAGE for every table |
| D4 | Eventhouse `dom_ctrader` after migration | keep (KQL real time, warm-up, fallback) / retire | **keep** until P10 data shows Fabric SQL fully replaces it. **Superseded 2026-11-23: retire** (§13) | **Superseded 2026-11-23: retire** (§13). **Open:** the owner OK to delete the Fabric Eventstream / Eventhouse items |
| D5 | `ts_recv` in the cTrader collector (adds a column to `agg_dom`) | yes / no | **yes** (additive; needed for latency analysis) | **Decided, done on the bus** (`ts_recv` on every envelope; the Event Hub body and an `agg_dom` column are moot) |
| D6 | Live cTrader spot stream `ct_spot` | yes / no | **yes**: live ticks without waiting for the daily backfill; the backfill becomes a check | **Decided, done** (`ct_spot` live in QuestDB and `market.ct_spot`) |
| D7 | Eventstream throughput level and retention | as is / raise | **as is** (the bus is the buffer). U1 confirmed the live values: Low, 1 day | **Moot** (Eventstream retired, §13) |
| D8 | Exact retention rule | `TTL 47 HOURS` (age < 48 h) / `TTL 48 HOURS` (age 48–49 h) | **47 HOURS (age < 48 h) + wall-clock backstop.** Owner decision 2026-11-21: the horizon is 48 h (it was 24 h, `TTL 23 HOURS`); one constant, `dataplane/p9.py` `QDB_RETENTION_HOURS = 48` | **Decided, live** (TTL 47 h on all tables) |
| D9 | Source of permanent trading data | journal sync (bots unchanged) / bots publish events | **journal sync** (no change to trading code) | **Decided, in place** (journal sync; the `tr.*` stream stays empty) |
| D10 | Repointing the sealed Binance confirmation's live loader to Fabric | allowed with an equivalence test + deviation note / freeze a parquet extract before TTL | **freeze an extract of the confirmation window and repoint with the test**, both | **Decided; partly verified.** A frozen extract and `research/binance_wide/DEVIATION_fabric.md` exist (the manifest lists BTCUSDT agg trades for 2026-11-21 00:00-14:00 UTC among its files). **Unverified:** that every dataset the sealed confirmation needs is frozen or in Fabric without gaps (`venv/bin/python research/binance_wide/freeze_extract.py verify`; see section 14.2) |

## 12. Risks

- **The bots have a critical dependency (QuestDB + the writers + the bus).** The planned mitigation, the KQL
  fallback while Eventhouse stays (D4), no longer exists (§13); the remaining mitigations are the bus replay and
  staged per-instance cut-over. A QuestDB or writer outage makes slots stale.
- **Single host:** the bus and the hot store share a disk with everything else. The unshipped tail
  (≤ 1–5 min) is lost if the host is lost.
- **The history dump currently loads QuestDB heavily** (536 % CPU, load average 14 on 8 cores) on the
  production host. The Binance collectors write to the same QuestDB. Rate-limit the dump and run it
  `nice`d.
- **The Fabric capacity is a trial (`FTL64`, started 2026-11-17 09:07 UTC per its name; P0, U2).**
  Fabric trials normally last 60 days, i.e. until about 2027-01-16, which is days after the sealed
  Binance confirmation becomes runnable (2027-01-08). When a trial ends, the workspace's Fabric items
  (Eventstream, Eventhouse, SQL database, Lakehouse) stop working and are deleted after the grace
  period unless the workspace is moved to a paid capacity. The whole permanent-store design depends
  on the owner buying an F SKU (or extending the trial) and reassigning `prod_axioma` before then.
  The exact end date and grace period are inferred from Microsoft's general trial terms, not read
  from this tenant.
- **Mirroring limits (U3, resolved):** clustered columnstore does not mirror, so every table is PK
  rowstore. Storage grows ≈ 3.3 GB/day instead of ≈ 1.7 GB/day (3 TB in ≈ 2.5 years).
- **Unused cost in Eventstream:** `dom_stream` also feeds an Activator (`My activator`) with every
  event. If no rule uses it, removing that destination saves CU (owner, Fabric UI).
- **The cTrader collector is in another repo** with Twisted. The asyncio/NATS bridge is the riskiest
  code change and is tagged architect.
- **TTL semantics (U5)** must be proven before P9. The backstop job covers idle tables either way.

## 13. Outcome 2026-11-23: one cTrader source (48449283), Eventhouse retired

Owner decision 2026-11-23: *"We will be retiring Eventstream anyway. Just use that 48449283 for data source. All
cTrader accounts can be both a data source or trade. This time, just use that to ingest data to QuestDB. I don't
care about the transition as long as those data are in KQL; you may also stop the Event Hub ingestion once all are
migrated."* Follow-up the same day: all bots may be stopped for the switch (journals, state and the strategy
catalog are kept).

- **Source.** cTrader market data comes only from account **48449283** (icmarketssc, live login; XAUUSD symbol
  id 41, BTCUSD 114), collected `SINK=bus` → `qdb-writer` → QuestDB `ct_depth` / `ct_spot` → `fabric-shipper` →
  Fabric `market.ct_depth`. Account 48664595 (DEMO) is the bots' execution account only; its collectors stop.
- **Same prices.** Over the hours both accounts were collected (2026-11-22 05:30 → 2026-11-23 04:10 for BTCUSD,
  23:03 → 04:10 for XAUUSD), the 10 s bucket mids differ by mean +0.002 bp (XAUUSD) / +0.006 bp (BTCUSD), sd
  0.28 / 0.57 bp, |p99| 1.3 / 2.1 bp; median spreads are identical (0.252 / 0.824 bp). The demo feed is a
  throttled copy (an event every ~0.37 s vs ~0.17 s): 48449283 has 1.9-2.0x the depth events per bucket.
- **P5 cutover** happened without the es-forwarder (never installed) and without the P5 gate, which became moot:
  nothing reads `agg_dom` any more. `check_p5` is kept as a tool but has no role. The `es_forwarder` consumer is
  no longer provisioned on `MD_CTRADER` (its leftover durable is deleted by hand, OPERATIONS.md).
- **P6.** The five CFD bots read their signal from the 48449283 streams with `[data] source = "questdb"` (no KQL
  fallback: Kusto never held 48449283/41, and its 48449283/114 rows end 2026-11-15). The parity gate is moot
  (there is no KQL copy to compare with); the QuestDB code path itself has been the bots' primary source since
  2026-11-22 02:12.
- **P7d.** `export_flat` reads QuestDB (`EXPORT_FLAT_SOURCE=questdb`, Fabric for backfills); the webapp reads
  QuestDB + Fabric only (`WEBAPP_RAW_SOURCE=platform`, `depth_source.PlatformDepth`), including the instrument
  list, book, ticks, activity and volume-at-price; the status page takes stream freshness from `ct_depth`.
- **P10 = retire.** Migration check (read-only, `python -m tools.fabric_sink.ct_depth_history --verify-only`):
  every `agg_dom` stream-day 2026-11-05 … 2026-11-22 has exactly as many rows in `market.ct_depth` as distinct
  (eventSeq, timestamp) keys in `agg_dom` (acgmarkets 49208255/136, 48449283/114 2026-11-07…15, 48664595/41 and
  /10026), keys compared one by one for 48664595 on 2026-11-22: 0 missing either way. 1 379 acgmarkets rows with
  epoch-zero timestamps are not migrated (by design). After the 48664595 collectors stop, the last partial day is
  verified the same way; then Event Hub ingestion stops and `agg_dom` keeps its history untouched until the owner
  approves deleting the Eventhouse / Eventstream items.
- **Still reading Kusto after the switch (follow-ups, none on the live path):** `research/leadlag/kusto.py`
  (Kusto for days not in `archive.kusto_agg_dom_*`), `research/binance1m/cfd.py` and
  `research/strategy_factory/sources.py` (pinned to 48664595), `tools/trade_warehouse` scorecard `--quotes kusto`
  (default; degrades to journal bars without rows), `webapp/build_vap.py` (manual CLI), the bots' `kql-check` /
  `qdb-check --against-kql` tools, `dataplane/check_p5.py`. Each must move to `market.ct_depth` (or be dropped)
  before the Eventhouse is deleted.


## 14. Current state (2026-11-24)

Sources: the code and `deploy/` in the repo, read-only queries of the live host on 2026-11-24 (systemd, the NATS
monitor at 127.0.0.1:8222, QuestDB `tables()`), and [SYSTEM_MAP.md](SYSTEM_MAP.md) where noted. Anything not
re-checked is marked **unverified** with the command that would check it.

### 14.1 Phase status

| Phase | Status | Detail |
|---|---|---|
| **P0** Verify | done; two owner checks open | U1–U6 answered in §9. U1 (Eventstream editor) and U2 (trial end, CU headroom) need the owner in the Fabric UI |
| **P1** History in Fabric | done to 2026-11-21 13:00 UTC | Dump of `ct_tick`, `bn_*`, `at_*`, `metrics_*`, archive into Fabric SQL `axioma-research` (36 tables, PK rowstore or heap, all mirrored). Per-day verification is in `meta.load_log`. Not re-checked today (**unverified**: `venv/bin/python -m tools.fabric_sink verify`). Later data arrives through the shipper |
| **P2** Bus + library | done, gate passed 2026-11-21 | NATS 2.15.2 container, streams MD_CTRADER, MD_BINANCE, OPS, TR (§3.1); soak 10 k msg/s, 0 loss |
| **P3** Binance via bus | done, gate passed 2026-11-21 17:52–18:11, cut over 18:13 | Since 2026-11-23 16:05–16:11 the Rust `bn-collector` (collectors) and Rust `bn-qdb-writer` (`dataplane-bn-writer`) run in production; Python `binance_collector/` is rollback-only |
| **P4** Fabric shipper | deployed 2026-11-21 13:56, running; **gate not passed** | `dataplane-fabric-shipper` ships MD_BINANCE, OPS and MD_CTRADER (`SHIP_STREAMS` in `/etc/dataplane/fabric-shipper.env`). The gate (`python -m dataplane.check_p4 --hours 72`, equal hourly counts) **failed on the Binance count mismatch of 2026-11-23 15:00–16:00 UTC; the owner accepted that hour as data loss** (it is not to be repaired). MD_BINANCE shipping stopped after Fabric's last row (2026-11-23 14:04) and resumed 2026-11-24 01:11 from the next stream sequence; on 2026-11-24 the shipper's `MD_BINANCE/fabric_shipper` and `MD_CTRADER/fabric_shipper` pending counts were 0. **Unverified:** that no other hour differs (`python -m dataplane.check_p4 --hours 72`), and the forced-stop (2 h catch-up) test |
| **P5** cTrader via bus | cut over 2026-11-23; **gate vacuous** | The bus is the only cTrader path (account 48449283; the 48664595 collectors were removed). The gate compares `ct_depth` with `agg_dom`, and **account 48449283 has no `agg_dom` rows**, so `check_p5` can only list its streams as "no reference": nothing was compared. The history side is verified separately: every `agg_dom` stream-day 2026-11-05 → 11-22 equals `market.ct_depth` (`python -m tools.fabric_sink.ct_depth_history --verify-only`; result recorded in §13, not re-run today). The `es-forwarder` was never installed |
| **P6** Bots on QuestDB | merged; **parity unverified** | `qdb_source.py`, `[data] source = "questdb"`, `[signal]` per symbol. The bots were moved to QuestDB on 2026-11-23 with `[signal]` 48449283; **no bot is deployed now** (SYSTEM_MAP §5). `autotrade qdb-check` reads the bot's own **execution** account (`ctrader_autotrade/autotrade/qdbcheck.py:43`, `st.secrets.account_id`), not the signal account, so it does not show parity for the feed the bots trade on. There is also no KQL copy of 48449283 to compare against |
| **P7a** Trading data | done | `trade_warehouse sync` writes QuestDB `at_*` and Fabric `trading.*` directly (cron, 5 min); the `TR` stream is empty. The Monday scorecard reads Fabric |
| **P7b** Backfill | done | `ctrader_backfill` writes Fabric `market.ct_tick` (daily top-up, 03:23 UTC) |
| **P7c** Research loaders | merged; follow-ups open | `research/common/fabric.py`. `leadlag/kusto.py` still falls back to Kusto; `binance1m/cfd.py` and `strategy_factory/sources.py` are pinned to 48664595 (no new rows). See §13 for the full list |
| **P7d** Bars + webapp | done, switched 2026-11-23 | `export_flat` reads QuestDB (`EXPORT_FLAT_SOURCE=questdb`), writes SQLite and Fabric `bars.*`; webapp `WEBAPP_RAW_SOURCE=platform` (QuestDB + Fabric, no Kusto) |
| **P8** Status | done | data-platform sections in `webapp/status.py`. The sections do not yet list the Rust cTrader writer (§14.4) |
| **P9** QuestDB 48 h | done | HOUR partitions and `TTL 47 HOURS` on all 20 tables (verified 2026-11-24), `dataplane-qdb-retention.timer` active, `ct_tick` / `ct_backfill_log` dropped from QuestDB. `check_p9` PASS was recorded 2026-11-22 (not re-run today; **unverified**: `venv/bin/python -m dataplane.check_p9`). The last condition, "bots fine for a week", cannot be shown while no bot runs |
| **P10** Eventhouse | decided: retire; deletion open | Event Hub ingestion has stopped; `agg_dom` history is in `market.ct_depth`. Deleting the Fabric Eventstream / Eventhouse items needs the owner's explicit OK, after the Kusto readers in §13 are repointed. Whether the Fabric items still exist is **unverified** (Fabric UI or `GET /v1/workspaces/{id}/items`) |
| Rust components | in production | `bn-collector` (Binance, all four instances, since 2026-11-23 16:08–16:11), `bn-qdb-writer` as `dataplane-bn-writer` (since 2026-11-23 16:05) and as `dataplane-ct-writer` (MD_CTRADER, since 2026-11-24 00:14), `ct-collector` (cTrader, all six instances, since 2026-11-24 00:15–00:17). Systemd `NRestarts` was 0 on every unit checked on 2026-11-24. The Python writer handles OPS only (`WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER`); the Python collectors are rollback-only (delete the `rust.conf` drop-in, daemon-reload, restart). Long-run behaviour of `ct-collector` against the live broker is **unverified** beyond about a day of uptime |

### 14.2 The 2026-11-24 gate review is not passed

- **P4 failed** on the Binance hourly count mismatch of 2026-11-23 15:00–16:00 UTC. The owner accepted it as data
  loss. The review therefore has a known, accepted exception rather than a clean pass. MD_BINANCE was also at its byte
  limit and discarding its oldest messages around 2026-11-24 00:28 (SYSTEM_MAP), before the limit was raised to
  200 GiB; whether that cost Fabric any message is **unverified** (`python -m dataplane.check_p4 --hours 72`).
- **P5 is vacuous** for account 48449283: no `agg_dom` rows exist for it, so the count/key comparison compares nothing.
- **P6 parity is unverified**: `qdb-check` reads the execution account instead of the signal account
  (`qdbcheck.py:43`), and no bot runs.
- Consequence for P9's own gate and for the sealed Binance confirmation (2027-01-08): they depend on the P4 data
  being complete. QuestDB and Fabric disagree for the accepted hour (the cause is not established here); the confirmation's own frozen extract
  (D10) is separate.

### 14.3 Open owner decisions and open checks

- Delete the Fabric Eventstream / Eventhouse (P10), after the Kusto readers in §13 are repointed.
- Fabric capacity is a trial (`FTL64`; the end date is inferred as about 2027-01-16, not read from the tenant): buy an
  F SKU and move `prod_axioma` before then; check CU headroom (D2).
- Eventstream editor checks (U1): is a SQL destination offered, is the Activator `My activator` used.
- Execution-quote reference for the scorecard (SYSTEM_MAP §8, before 2026-11-30).
- Whether P5/P6 need a replacement proof now that the references no longer exist (§14.2).
- U8: whether `parity.py` plus `qdb-check` suffices as the feature-identity proof.

### 14.4 Known mismatches between code and the running system

- `dataplane/streams.py:36` says MD_BINANCE `max_bytes` 150 GB and its comment says Binance is not shipped to Fabric; live
  it is 200 GiB and shipped (§3.1). Provisioning would lower the limit.
- `dataplane/streams.py` still provisions the Python `MD_CTRADER/qdb_writer` durable, which nothing consumes (2.95 M
  pending on 2026-11-24).
- `dataplane/p9.py:69-70` `writer_of`: `ct_depth` / `ct_spot` map to `dataplane-qdb-writer`, so `qdb_recreate` of a ct
  table would stop the wrong unit; the live writer is `dataplane-ct-writer`.
- `webapp/status.py` (`BUS_CONSUMERS`, `PLATFORM_UNITS`) knows `bn_writer` and `dataplane-bn-writer` but not `ct_writer`
  or `dataplane-ct-writer`.
- `deploy/nats/nats-server.conf:13` comments "sum to 215 GB"; the figures it lists add to 213 GB.
