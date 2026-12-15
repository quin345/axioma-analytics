# Data flow and lineage: tick analytics

How a tick travels from the broker to a terminal panel, which process moves it, and what happens when something stalls. Table
definitions are in [04-PHYSICAL.md](04-PHYSICAL.md). The platform-wide service list is `docs/SYSTEM_MAP.md`.

## Architecture

```mermaid
flowchart LR
  API["cTrader Open API"] --> COL["ctrader-collector@ instance<br/>Python or Rust ct-collector"]
  COL -->|publish| NATS[("NATS JetStream MD_CTRADER<br/>72 h, 10 GB")]
  NATS -->|durable ct_writer| WR["dataplane-ct-writer<br/>bn-qdb-writer"]
  NATS -->|durable fabric_shipper| SH["dataplane-fabric-shipper"]
  WR --> QDB[("QuestDB ct_depth, ct_spot<br/>47 h TTL")]
  SH --> FAB[("Fabric market.ct_depth, ct_spot")]
  RET["qdb-retention timer<br/>every 10 min"] -->|coverage check then drop| QDB
  RET -.->|reads counts| FAB
  API -->|history| BF["ctrader_backfill cron<br/>03:23, last 7 days"]
  BF --> FTICK[("Fabric market.ct_tick<br/>market.ct_backfill_log")]
  QDB --> DS["webapp depth_source<br/>WEBAPP_RAW_SOURCE=platform"]
  FAB --> DS
  DS --> AN["analytics.py"]
  AN --> ROUTES["Flask api routes"]
  ROUTES --> TERM["terminal panels"]
  QDB --> EF["export_flat cron"]
  FAB -.->|backfill source| EF
  EF --> SQL[("SQLite metrics tables")]
  EF --> FMET[("Fabric bars.metrics tables")]
  AN --> VAP["vap refresh<br/>route or build_vap"]
  VAP --> VTAB[("SQLite and Fabric<br/>vap_run, vap_level")]
  SQL --> RES["research"]
  FMET --> RES
  FTICK --> RES
```

Notes on the diagram

- The collector instance is chosen per (broker, account, symbol). The Python collector and the Rust `ct-collector` are interchangeable through the systemd drop-in `deploy/ctrader-collector-rust.conf`; the same unit, env file, subjects and envelopes are used. The Rust build refuses `SINK` other than `bus` (exit 78).
- `ct_tick` is not read by the webapp. Only research reads it (`research/strategy_factory/sources.py`).
- The SQLite `vap_run` is written by `db.save_profiles`. A copy into Fabric is written by `webapp/export_vap_run.py` (`webapp/sql_mirror.py`); its docstring names a daily cron `/etc/cron.d/axioma-sql-mirror` that is not in `/etc/cron.d` on this host (checked 2026-12-15), and whether it targets `bars.vap_run` in `axioma-research` is not verified. The Fabric `bars.vap_run` rows (68) may therefore be stale.

## Lineage by panel

| Panel | Route | Reads | Source order |
| --- | --- | --- | --- |
| Spread, volatility, autocorrelation, order flow, impact, price | `/api/spread`, `volatility`, `acf`, `order-flow`, `impact`, `series` | `ct_depth` as 10 s buckets | QuestDB if the whole window is within 47 h, else Fabric; QuestDB error falls back to Fabric |
| Tick inter-arrival | `/api/tick-gaps` | `ct_depth` per-millisecond counts | same |
| Activity by hour, calendar | `/api/activity`, `/api/activity-days` | `ct_depth` counts | same |
| Book depth, raw ticks | `/api/book`, `/api/ticks` | newest `ct_depth` rows | QuestDB then Fabric |
| Volume at price | `/api/volume-at-price*` | SQLite `vap_run`, `vap_level` (read); derived from `ct_depth` buckets on refresh | SQLite |
| Instrument list, coverage | `/api/symbols`, `/api/asset-classes` | QuestDB streams seen in 47 h plus the SQLite catalogue | QuestDB, then catalogue |
| Venue comparison | `/api/compare` | `ct_depth` buckets and Binance buckets | as above |

Source: `webapp/depth_source.py` (`PlatformDepth`), `webapp/app.py`.

## One tick's journey

```mermaid
sequenceDiagram
  participant B as cTrader Open API
  participant C as ct-collector
  participant N as NATS MD_CTRADER
  participant W as ct-writer
  participant Q as QuestDB
  participant S as fabric-shipper
  participant F as Fabric
  participant A as webapp
  participant T as terminal
  B->>C: spot event (bid, ask, timestamp)
  B->>C: depth event (new and deleted quotes)
  C->>C: apply to order book, build aggregate (best, totals, imbalance, spreads), take latest spot timestamp as ts
  C->>N: publish ctrader.depth and ctrader.spot with ts_recv
  N->>W: pull, explicit ack
  W->>Q: write ct_depth and ct_spot, dedup on key
  N->>S: pull, batch up to 60 s or 100000 messages
  S->>F: bulk insert, ignore duplicate keys
  S->>N: ack after the copy, offset in meta.ship_offset
  T->>A: GET /api/spread and others, every poll
  A->>Q: 10 s buckets of the window
  Q-->>A: rows
  A->>A: analytics function
  A-->>T: JSON
```

Sources: `ctrader_collector/collector/main.py` (`on_spot`, `on_depth`), `ctrader_collector/collector/bus_sink.py`, `deploy/dataplane-fabric-shipper.service`, `dataplane/fabric_shipper.py`.

## Services, units and jobs

| Name | What | Definition | Code |
| --- | --- | --- | --- |
| `ctrader-collector@<broker>-<account>-<SYMBOL>` | one per stream; depth and spot to the bus; env in `/etc/ctrader-collector/<instance>.env` | `deploy/ctrader-collector@.service`, `deploy/ctrader-collector-rust.conf` | `ctrader_collector/`, `rust/ct-collector/` |
| NATS `MD_CTRADER` | stream `md.ctrader.>`, 72 h, 10 GB, durables `ct_writer` (unit-created) and `fabric_shipper`; `qdb_writer` provisioned in the spec | `deploy/nats/` | `dataplane/streams.py` |
| `dataplane-ct-writer` | bus to QuestDB; `BN_STREAM=MD_CTRADER`, no lag cap, `BN_MAX_BATCH_MSGS=10000`, `CPUQuota=10%`, `MemoryMax=256M` | `deploy/dataplane-ct-writer.service` | `rust/bn-qdb-writer/` |
| `dataplane-fabric-shipper` | bus to Fabric `market.*`; `MemoryMax=2G`; overrides in `/etc/dataplane/fabric-shipper.env` | `deploy/dataplane-fabric-shipper.service` | `dataplane/fabric_shipper.py` |
| `dataplane-qdb-retention.timer` | `OnCalendar=*:07/10`, runs the oneshot service | `deploy/dataplane-qdb-retention.timer`, `.service` | `dataplane/qdb_retention.py`, `dataplane/p9.py` |
| `axioma-ctrader-backfill` cron | `23 3 * * *`, `FROM` = 7 days ago, `flock`, `nice 10`; log `/var/log/axioma/ctrader-backfill.log` | `deploy/axioma-ctrader-backfill.cron` | `tools/ctrader_backfill/run_all.sh`, `runner.py` |
| `axioma-flat` cron | `export_flat.py` every minute (1m), `*/5` (5m), `*/15`, `*/30`, hourly; `EXPORT_FLAT_SOURCE=questdb`, `EXPORT_FLAT_FABRIC=1` | `deploy/axioma-flat.cron` | `webapp/export_flat.py`, `webapp/bars_sink.py` |
| VAP refresh | `POST /api/volume-at-price/refresh` from the terminal's Run button, and on first request; `build_vap.py` is a cron script (still reads Kusto) but no cron for it exists in `/etc/cron.d` (checked 2026-12-15) | `webapp/app.py` | `webapp/build_vap.py` |
| `axioma` | gunicorn webapp; drop-in `WEBAPP_RAW_SOURCE=platform` | `deploy/axioma.service.d/raw-source.conf` | `webapp/` |

## Rates and volumes

| Measure | Value | Source and date |
| --- | --- | --- |
| MD_CTRADER message rate | about 5 messages/s, about 16,000 rows/hour | `deploy/dataplane-ct-writer.service` comment, 2026-11-23 |
| Depth event rate | 147, 158 and 265 events/min per stream (about 10/s in total); peak 339/min per stream; 0.4 to 0.75 KB per row including levels | `docs/DATA_PLATFORM.md:68`, Kusto-era measurement |
| Message size | about 1 KB for cTrader | `deploy/dataplane-ct-writer.service` comment |
| Backfill | at most 10,000 ticks per response, at most 2 requests/s (API limit 5/s), windows of one UTC day, both sides of a day in flight together | `tools/ctrader_backfill/README.md`, `session.py:23` |
| Stream and table sizes | see the row counts in [04-PHYSICAL.md](04-PHYSICAL.md) | catalog 2026-12-14 |

The two collector rates come from different measures and dates (writer comment 2026-11-23; Kusto-era measurement, undated). They are
not reconciled here.

## Failure and stall behaviour

| Situation | Behaviour | Source |
| --- | --- | --- |
| Spots flow but no depth event for 300 s (`stall_seconds`, 0 = off) | collector exits 1; systemd `Restart=always`, `RestartSec=10` brings it back | `ctrader_collector/collector/main.py:114`, `config.py`, unit |
| Depth event before any spot timestamp | the event is skipped with a warning | `main.py:73` |
| Disconnect, cTrader error, rejected or invalidated token | exit 1 and restart; no reconnect inside the process | `deploy/ctrader-collector@.service` header |
| NATS down | not fatal; messages buffer in the collector up to 100,000 messages or 48 MB (`BUS_BUFFER_MSGS`, `BUS_BUFFER_MB`); beyond that the oldest are dropped and appear downstream as a (run, pseq) gap; `BUS_FATAL_SECONDS` > 0 makes an outage fatal (default 0) | `ctrader_collector/collector/bus_sink.py`, unit header |
| Writer behind after a QuestDB outage | no lag cap: the backlog is written, not skipped; the stream keeps 72 h | `deploy/dataplane-ct-writer.service` |
| Fabric or network down | the shipper does not ack; JetStream redelivers; primary keys make the replay idempotent | `deploy/dataplane-fabric-shipper.service` |
| Partition older than 47 h but not all in Fabric | `qdb-retention` refuses to drop it, exits 1 (unit failed); the TTL still evicts on commit | `deploy/dataplane-qdb-retention.service`, `dataplane/p9.py` |
| QuestDB read fails in the webapp | falls back to Fabric for the window | `webapp/depth_source.py`, `PlatformDepth._try_qdb` |
| Backfill rate-limit answer | retried with 5, 20, 60 s backoff; any other error aborts the run; an expired token aborts | `tools/ctrader_backfill/README.md` |
| Backfill day ending within 1 h of now | written but not checkpointed ("partial"), fetched again next run | `tools/ctrader_backfill/runner.py:13` |
| `export_flat` run overlaps the previous | `flock -n` skips it; `--recent` re-exports the last slots so a skipped run heals | `deploy/axioma-flat.cron` |
