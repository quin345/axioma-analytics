# Rebuild reference: how the last host was set up

The Vultr VM that ran everything below has been removed (reported 2026-12-17). **Nothing here is running.** These are the
sections of `SYSTEM_MAP.md` as they stood, last checked live on 2026-11-24, kept so that a new host can be built from them.
Paths, start times and statuses describe the old machine.

## 1. At a glance

```mermaid
flowchart LR
  subgraph Brokers["cTrader (collected feed)"]
    ICM[icmarketssc 48449283 live<br/>XAUUSD 41, EURUSD 1]
    ICM2[icmarketssc 21643149 live<br/>GBPUSD 2]
    ACG[acgmarkets 49208255<br/>NAS100.pro 141, US500.pro 145, USOIL.pro 146]
  end
  subgraph Binance["Binance USD-M futures"]
    BN[BTCUSDT · ETHUSDT<br/>XAUUSDT · SOLUSDT]
  end
  DEMO[cTrader DEMO 48664595<br/>icmarketssc: execution only]

  ICM -->|ct-collector@ SINK=bus| BUS[(NATS JetStream)]
  ICM2 -->|ct-collector@| BUS
  ACG -->|ct-collector@| BUS
  BN -->|bn-collector@ SINK=bus| BUS
  BUS -->|ct-writer / bn-writer / qdb-writer| QDB[(QuestDB 47 h<br/>ct_depth ct_spot bn_* at_*)]
  BUS -->|fabric-shipper| FAB[(Fabric SQL<br/>market.* bars.* trading.*)]
  QDB -->|export_flat cron| SQL[(SQLite axioma.db<br/>metrics_1m…1h)]
  QDB -->|10 s buckets, signal from collected stream| BOT[7 autotrade bots<br/>1m, demo 48664595]
  BOT -->|orders| DEMO
  BOT --> JRN[(journals<br/>state/*/autotrade.db)]
  JRN -->|trade-warehouse sync, 5 min| QDB
  JRN --> FAB
  QDB --> WEB[webapp /analytics /status]
  FAB --> WEB
  SQL --> RES[research/]
  FAB --> RES
  KQL[(Kusto agg_dom<br/>history only, no new rows)] -.->|few tools, §4| RES
```

## 2. Running services

Checked with `systemctl list-units` on 2026-11-24 23:00 UTC: all rows below are `active (running)` (timers `waiting`).

| Service | What it does | Code | Writes to | Notes |
|---|---|---|---|---|
| `ctrader-collector@icmarketssc-48449283-{XAUUSD,EURUSD}`, `@icmarketssc-21643149-GBPUSD`, `@acgmarkets-49208255-{NAS100,US500,USOIL}.pro` (6 instances) | Live depth and spots, bus only (`SINK=bus` in every env file in `/etc/ctrader-collector/`). All six run the **Rust `ct-collector`** (`/usr/local/bin/ct-collector`, template drop-in `/etc/systemd/system/ctrader-collector@.service.d/rust.conf` = `deploy/ctrader-collector-rust.conf`; started 2026-11-24 00:16–00:17 UTC). Account 48449283: symbol ids 41 XAUUSD, 1 EURUSD; 21643149: id 2 GBPUSD; acgmarkets 49208255: ids 141, 145, 146. No collector for 48449283/114 BTCUSD or for the demo account 48664595 (both retired 2026-11-23, env files archived under `/root/axioma-archive/`; a disabled acgmarkets XAUUSD env sits in `/etc/ctrader-collector/disabled/`). Access token read at start from `/etc/axioma/tokens/accounts/<id>.json`; the process exits and is restarted when the token is invalidated. Managed from `/admin/collectors` (Stop/Start/Remove/Add) via the root helper `/usr/local/sbin/collector-ctl` | `rust/ct-collector/` (live); `ctrader_collector/` (Python, rollback: delete `rust.conf`, daemon-reload, restart) | NATS `MD_CTRADER` | The unit `Description=` text still says "-> Event Hub -> KQL" (`deploy/ctrader-collector@.service:34`); cosmetic, the units publish to the bus only |
| `binance-collector@{BTCUSDT,ETHUSDT,XAUUSDT,SOLUSDT}` | Top 5 book levels, top of book, trades, mark/index/funding. Rust `bn-collector` (`/usr/local/bin/bn-collector`, drop-in `binance-collector@.service.d/rust.conf` = `deploy/binance-collector-rust.conf`, so admin-made instances are Rust too). Drops the newest messages when its outbox is full (`md_dropped` in "sink stats"). Managed from `/admin/collectors` via `/usr/local/sbin/binance-collector-ctl` | `rust/bn-collector/` (Python `binance_collector/` kept for rollback) | NATS `MD_BINANCE` | env files of removed symbols (XAUTUSDT, XAGUSDT, PAXGUSDT) are archived in `/root/axioma-archive/binance-collector-*`; their history stays in Fabric |
| `nats` (docker `nats:2.15.2`) | Local event bus, 127.0.0.1:4222 (monitor 8222). Streams (monitor 2026-11-24 23:00): `MD_CTRADER` (10 GiB cap, 72 h max age; 5.1 GB used) with consumers `ct_writer`, `fabric_shipper`, and an idle `qdb_writer` (2.95 M pending, kept for rollback); `MD_BINANCE` (200 GiB cap, 72 h; **214.7 GB used = at its cap**, so the oldest messages are discarded by the limit) with consumers `bn_writer`, `fabric_shipper` (0 pending); `OPS` (1 GiB, 7 d) and `TR` (2 GiB, 7 d), each with `fabric_shipper` and `qdb_writer`. `max_file_store` 240 GB | `dataplane/`, `deploy/nats/` (conf in `/etc/nats/`) | `/var/lib/nats` | Disk: `/` 600 GB, 21 % used |
| `dataplane-bn-writer` | Rust MD_BINANCE → QuestDB: durable `bn_writer`; writes `bn_book_ticker`, `bn_agg_trade`, `bn_book_l5`, `bn_depth_snapshot`, `bn_mark_price`, plus `dp_gap`/`dp_visibility`/`dp_writer_event`. Lag cap: more than 120 s or 2 M messages behind → skips to the stream end and records `dp_gap` `src=lagskip:MD_BINANCE` (status page "lag skips" warns for 24 h). `CPUQuota=50%`. Running since 2026-11-23 16:05 UTC | `rust/bn-qdb-writer/` (`/usr/local/bin/bn-qdb-writer`, unit `deploy/dataplane-bn-writer.service`) | QuestDB | The binary was replaced 2026-11-24 00:14 UTC by a build that adds `WRITE_CTRADER`; this unit's process predates it (output unchanged) |
| `dataplane-ct-writer` | Rust MD_CTRADER → QuestDB (same binary with `WRITE_CTRADER=1`): durable `ct_writer`; writes `ct_depth` / `ct_spot` plus `dp_*` tables; no lag cap (`LAG_CAP_S=0`); `BN_MAX_BATCH_MSGS=10000`, `CPUQuota=10%`, `MemoryMax=256M`. Running since 2026-11-24 00:14 UTC | `rust/bn-qdb-writer/`, unit `deploy/dataplane-ct-writer.service` | QuestDB | rollback: remove `MD_CTRADER` from `WRITER_EXCLUDE_STREAMS` on the Python writer, disable this unit |
| `dataplane-qdb-writer` | Python bus → QuestDB writer for **OPS only** (`bn_collector_event`): `WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER` in `/etc/dataplane/qdb-writer.env`. Running since 2026-11-24 00:14 UTC | `dataplane/qdb_writer.py` | QuestDB | TR stream has a `qdb_writer` durable with no pending messages |
| `dataplane-fabric-shipper` | Bus → Fabric SQL `market.*`: `SHIP_STREAMS=MD_BINANCE,OPS,MD_CTRADER` in `/etc/dataplane/fabric-shipper.env` (template `deploy/dataplane-fabric-shipper.env.example`); 60 s or 100 000 messages per batch, ack after copy, progress in `meta.ship_offset`; `Nice=19` drop-in. Restarted 2026-11-24 01:11 UTC when MD_BINANCE shipping was re-enabled; both `fabric_shipper` durables show 0 pending now | `dataplane/fabric_shipper.py` | Fabric SQL `axioma-research` | |
| `dataplane-qdb-retention.timer` | Every 10 minutes: QuestDB retention backstop (keeps 47 h, drops only hours Fabric holds) | `dataplane/qdb_retention.py` | QuestDB | |
| `questdb` (docker `questdb/questdb:10.1.0`) | Local time-series DB, 127.0.0.1:9000/8812/9009 | — | `/var/lib/questdb` | up 4 days |
| `axioma` | Flask webapp (terminal, `/analytics`, `/status`), gunicorn behind nginx. Started 2026-11-24 05:09 UTC (after the stream-key commit `0d00cd3`). Drop-ins `axioma.service.d/fabric.conf` (`FABRIC_SERVER`/`FABRIC_DATABASE`) and `raw-source.conf` (`WEBAPP_RAW_SOURCE=platform`): every cTrader read is QuestDB `ct_depth` (≤ 47 h) + Fabric `market.ct_depth`; no Kusto query is issued, but the process still builds a `KustoReader` and `load_config` still requires `KUSTO_*` env (`webapp/app.py:48`, `webapp/config.py:108,145-146`). Binance venue from QuestDB `bn_*` ≤ 47 h and Fabric `market.bn_*` older (`WEBAPP_BINANCE`, `WEBAPP_BINANCE_FABRIC`); `/api/compare` basis BTCUSDT↔BTCUSD, XAUUSDT↔XAUUSD. `/status` names and retires streams per (broker, account, symbol_id) from `deploy/ctrader_streams.toml` + overlay `/etc/axioma/ctrader_streams.local.toml` | `webapp/` | SQLite `axioma.db` (VAP records) | |
| `axioma-admin` | Admin app (cTrader ID login, `/admin/collectors`, `/admin/status`, `/admin/deploy`, `/admin/catalog`, `/admin/research`; on branch `feat/dual-investment-dedupe-strike`, not merged: `/admin/dual-investment`, read-only Binance Dual Investment APR ranking with multi-select filters (repeated `optionType`, `invest`, `target`; plus `minapr`, `tenor`, `dedupe=1` = one listing per strike, applied to the cached result), every listing ranked (all pages of each query are read), top 10 shown by default or top 100 with `show=top100`, and a Refresh button that fetches only the requests the selected types / invest coins / target coins can match, module `admin_app/dual_investment.py`; the product-list call is signed with `BINANCE_API_KEY` / `BINANCE_API_SECRET` from the environment or the main checkout `.env`), gunicorn 127.0.0.1:8100 (1 worker, 4 threads). Started 2026-11-24 05:59 UTC (after the Start-action commit `68b19b3`). Root helpers installed in `/usr/local/sbin/` and byte-identical to the repo files at `8c43ed9`: `collector-ctl`, `binance-collector-ctl`, `autotrade-ctl` (audit logs `/var/log/axioma/*-ctl.log`) | `admin_app/`, `ctrader_collector/ops/`, `binance_collector/ops/`, `ctrader_autotrade/ops/` | token store, unit/env files via the helpers | |
| `ctrader-autotrade-*` (7 bots) | See §5 | `ctrader_autotrade/` | per-bot journals | |
| `nginx` | Reverse proxy | — | — | not re-checked in this pass (`systemctl is-active nginx`) |

All services run from the **main checkout** `/root/axioma-analytics` (never from a worktree).

## 3. Scheduled jobs

Files in `/etc/cron.d/`: `axioma-flat`, `axioma-trades-live`, `axioma-trades-report`, `axioma-trade-warehouse`, `axioma-ctrader-backfill` (plus the system `certbot`, `e2scrub_all`). root has no personal crontab.

| Schedule (UTC) | Job | File |
|---|---|---|
| every 1 / 5 / 15 / 30 / 60 min | `export_flat.py --timeframe {1m,5m,15m,30m,1h} --recent N`: QuestDB `ct_depth` (`EXPORT_FLAT_SOURCE=questdb`, every stream the collectors publish) → SQLite `metrics_*` **and** Fabric `bars.*` (`EXPORT_FLAT_FABRIC=1`; `FABRIC_SERVER`/`FABRIC_DATABASE` set in the cron file); runs as root only to read `.env`, then `runuser -u axioma` | `/etc/cron.d/axioma-flat` = `deploy/axioma-flat.cron` |
| (no job lines) | `axioma-trades-report` and `axioma-trades-live` contain only comments and variables: no trades-report job is scheduled for any bot | `/etc/cron.d/axioma-trades-report`, `/etc/cron.d/axioma-trades-live` |
| every 5 min | `python -m tools.trade_warehouse sync`: all journals (`ctrader_autotrade/state/**/autotrade.db`) → QuestDB `at_*` and Fabric `trading.*` | `/etc/cron.d/axioma-trade-warehouse` = `deploy/axioma-trade-warehouse.cron` |
| Monday 06:00 | one more `sync`, then `python -m tools.trade_warehouse scorecard --source fabric` → `/var/log/axioma/execution-scorecard.log`. The line has no `--quotes` flag, so the default `--quotes kusto` applies and **this job queries Kusto** (`tools/trade_warehouse/__main__.py:212`) | same file |
| 03:23 daily | `tools/ctrader_backfill/run_all.sh` for the last 7 days (`BROKERS` default `icmarketssc-48449283`, XAUUSD): read-only Open API → Fabric `market.ct_tick`; QuestDB `ct_tick` only while that table exists (`BACKFILL_QDB` unset = auto, `tools/ctrader_backfill/__main__.py:3-4`; the table does not exist now). Last log line 2026-11-24 03:24 | `/etc/cron.d/axioma-ctrader-backfill` = `deploy/axioma-ctrader-backfill.cron` (+ `.logrotate`) |
| 00:00 daily + up to 1 h random delay | `token-refresh-accounts.timer`: `python -m token_refresh --accounts` refreshes every `/etc/axioma/tokens/accounts/<id>.json` pair with less than 72 h left (`admin_app/account_tokens.py` `THRESHOLD_S`); last run 2026-11-24 00:14, next 2026-11-25 00:58 | `/etc/systemd/system/token-refresh-accounts.timer` = `deploy/token-refresh-accounts.timer` |
| every 10 min | `dataplane-qdb-retention.timer` (§2) | `deploy/dataplane-qdb-retention.timer` |
| weekly (logrotate) | audit logs of the root helpers `/var/log/axioma/{collector-ctl,binance-collector-ctl,autotrade-ctl}.log`: 26 weeks, compressed; other axioma logs have their own `/etc/logrotate.d/axioma-*` | `/etc/logrotate.d/axioma-helpers` = `deploy/axioma-helpers.logrotate` |

## 4. Data stores

| Store | Location | Holds | Written by | Read by |
|---|---|---|---|---|
| QuestDB | `/var/lib/questdb` | Tables now present (20): `ct_depth`, `ct_spot` (HOUR partitions, TTL 47 h; `ct_depth` spans 2026-11-23 00:00 → now), `bn_book_ticker`, `bn_agg_trade`, `bn_book_l5`, `bn_depth_snapshot`, `bn_mark_price`, `bn_collector_event` (schema: `binance_collector/SCHEMA.md`), `dp_gap`, `dp_visibility`, `dp_writer_event`, and the trade warehouse `at_run`, `at_signal`, `at_order`, `at_fill`, `at_trade`, `at_risk_event`, `at_transition`, `at_bar`, `at_schema_version` (every row labelled `instance`, `timeframe`, `run_mode`). `ct_tick` and `ct_backfill_log` are Fabric-only (`dataplane/p9.py:54`) and absent from QuestDB. Defined but not created yet (branch `feat/bn-extra-streams`; the bn-writer creates them at its first start on that build; DDL `dataplane/rows/questdb.py` `BN_EXTRA_DDL`): `bn_force_order`, `bn_trading_session`, `bn_book_l20`, in `p9.BN_TABLES` (retention, coverage `market.*`) | ct/bn/qdb writers, trade-warehouse sync | bots (`ct_depth`, `bn_book_ticker`), export_flat, webapp, research, scorecard |
| Fabric SQL `axioma-research` | Fabric workspace `prod_axioma` | schemas `market` (`ct_depth`, `ct_tick`, `ct_backfill_log`, `bn_*`), `trading`, `bars`, `archive` (incl. `kusto_agg_dom_*` parquet copies), `meta`; every table PK rowstore, mirrored to OneLake. Permanent research store | fabric-shipper, export_flat, trade-warehouse sync, backfill, `tools/fabric_sink` | webapp (older than QuestDB's window), research, scorecard |
| Kusto `dom_ctrader` (Fabric Eventhouse; URI in `.env`) | Fabric | **History only, no new rows since the 2026-11-23 cutover**: `agg_dom`, `dom_book_snapshot`, `metrics_5m`. Every `agg_dom` row is in Fabric `market.ct_depth` (verified per stream-day). Nothing writes to it | nothing | the readers below |
| SQLite `axioma.db` | `webapp/data/axioma.db` | `metrics_1m/5m/15m/30m/1h` bars, VAP records | export_flat cron, webapp | research screens, webapp |
| Autotrade journals | `ctrader_autotrade/state/<instance>/autotrade.db` for the 7 live bots; archived journals of deleted bots under `/root/axioma-archive/<name>-<UTC>/state/` (ax1m, ax5m, ax15m, ax30m, ax1h and the `-bn` variants are archived or absent; `ctrader_autotrade/reports/` still holds old per-instance reports of ax1m, ax5m, ax15m, ax30m, ax1h, ax5m-bn) | runs, signals, orders, fills, trades, risk events, transitions (schema v2: broker/local clocks, quotes at decision/send/fill, latency legs, slippage, spread paid, error codes) | each bot | trade-warehouse sync, analysis |
| Account token store | `/etc/axioma/tokens/accounts/<ctidTraderAccountId>.json` (+ `.lock`, `.prev`, `.status.json`); token-free ID records in `/etc/axioma/tokens/ctids/` | Present now: 21643149, 48249112, 48449283, 48664595, 48935994, 49208255. One shared token pair per cTrader ID, written to every account it lists (two IDs logged in). The only token copies on the host (static token lines removed from `ctrader_autotrade/.env` and `/etc/ctrader-collector/*.env`). Refresher needs `/etc/axioma/ctrader-app.env` | admin page (ID login callback), `token-refresh-accounts.timer`, a bot after a rejected token | bots, collectors (read only, at start), tick backfill (read only) |
| Streams overlay | `/etc/axioma/ctrader_streams.local.toml` (+ repo `deploy/ctrader_streams.toml`) | 8 entries, every one with `broker`: 48449283 {1 EURUSD, 114 BTCUSD retired}, 21643149/2 GBPUSD, 48664595 {41 XAUUSD retired, 10026 BTCUSD retired}, acgmarkets 49208255 {141, 145, 146 `.pro`} | collector-ctl | webapp, admin deploy page, collector guard |
| Research caches | `research/leadlag/cache`, `research/binance_wide/cache`, `research/binance1m/cache`, `research/strategy_factory/cache` (gitignored) | Binance archive downloads, Kusto pulls, Fabric chunk cache | research | research (the sealed confirmation needs `binance_wide/cache`) |
| Research outputs | `research/output/` (gitignored, regenerable) | reports, plots, CSVs | research runs | owner |
| Strategy catalog | `research/strategy_catalog/` (committed): `<name>/strategy.toml` for every strategy (origin `research` or `legacy`), card.json/card.md for research ones, `INDEX.md`, `index.json` | strategy artifacts, verdicts | `research/strategy_factory` runs (`python -m research.strategy_factory artifacts` regenerates) | admin `/admin/catalog`, `/admin/deploy`, `/admin/research` |
| Backfill checkpoint | `tools/ctrader_backfill/checkpoint.jsonl` (gitignored) | days already backfilled | backfill | backfill |

**What still reads Kusto** (grep of `azure.kusto` / `KustoClient` / `KustoReader` in the repo, and of `/etc/cron.d/axioma-*` and the axioma units, 2026-11-24):

| Reader | Kusto use | Active now? |
|---|---|---|
| `tools/trade_warehouse` `scorecard` (default `--quotes kusto`, `quotes.py`) | reference quotes from `agg_dom` | **Yes**: the Monday 06:00 cron line (§3) does not pass `--quotes`. The `agg_dom` rows for the demo execution account 48664595 stopped at the cutover, so delay legs fall back to journal bars |
| `webapp/app.py` / `webapp/kusto_client.py` | builds a `KustoReader` at import; queries only when `WEBAPP_RAW_SOURCE` is not `platform` | Object created, no query (production sets `platform` in `raw-source.conf`); `KUSTO_*` env still mandatory |
| `webapp/export_flat.py` | default `--source kusto` | No: the cron sets `EXPORT_FLAT_SOURCE=questdb` |
| `webapp/build_vap.py` | `KustoReader` for volume-at-price | No cron or unit runs it |
| `research/leadlag/kusto.py` (used by `leadlag/run.py`, `binance_wide/run.py`, `confirm.py`, `freeze_extract.py`, `binance1m/cfd.py`) | falls back to Kusto for days not in `archive.kusto_agg_dom_*` / Fabric | Only when a research run is started by hand |
| `research/binance1m/cfd.py:28`, `research/strategy_factory/sources.py:283` | pinned to account 48664595 (no new rows) | Research runs by hand |
| `ctrader_autotrade` `kql_source.py`, `autotrade kql-check`, `data-check --compare-kql`, `qdb-check --against-kql` | read-only checks | Only when run by hand; no deployed bot has `[data] source = "kql"` |
| `dataplane/kql.py`, `dataplane/check_p5.py` | P5 comparison tools | Only when run by hand |

The Eventhouse and Eventstream items are still present in Fabric. No unit, cron job or deployed bot reads them except the Monday scorecard's quote lookup. Deletion awaits the owner (§8).

Disk: `/` 600 GB, 120 GB used (21 %) at 2026-11-24 23:00 UTC. Load average 6.4 / 5.1 / 4.3 on this host.

## 5. Autotrade instances

Seven bots run as systemd units `ctrader-autotrade-<name>.service` (installed by the admin deploy page via `autotrade-ctl`; `User=root`, `CPUQuota=50%`, `MemoryMax=512M`, `Restart=on-failure`, no restart after exit 2 or 3). Each: timeframe `1m`, execution account **DEMO 48664595** (`--mode demo --exec taker`), `[strategy] stop_k = 4.0`, config `ctrader_autotrade/config.<name>.toml` (gitignored, in the main checkout), state `ctrader_autotrade/state/<name>/`.

| Instance | Symbol | Signal source (`[data] source`) | Started (UTC) |
|---|---|---|---|
| `xauusd-bot` | XAUUSD | cTrader 48449283 / symbol 41 (`questdb`) | 2026-11-24 06:02 |
| `eurusd-bot` | EURUSD | cTrader 48449283 / 1 (`questdb`) | 2026-11-24 06:07 |
| `gbpusd-bot` | GBPUSD | cTrader 21643149 / 2 (`questdb`) | 2026-11-24 06:05 |
| `us500-bot` | US500 | cTrader acgmarkets 49208255 / 145 (`questdb`) | 2026-11-24 05:15 |
| `btcusd-bot` | BTCUSD | Binance BTCUSDT (`questdb_binance`) | 2026-11-24 06:00 |
| `ethusd-bot` | ETHUSD | Binance ETHUSDT (`questdb_binance`) | 2026-11-24 06:00 |
| `xauusd-bn-signal` | XAUUSD | Binance XAUUSDT (`questdb_binance`) | 2026-11-24 06:00 |

No running config sets `[strategy] take_profit_k` (grep of the seven config files). The take-profit code is in `main` (commit `d0d6c4f`, 2026-11-24 07:23 UTC) but the bots were started before it; they run the code loaded at their start (unverified that the on-disk code was not changed in between: `git log -1 --format=%cd main -- ctrader_autotrade/autotrade`).

The earlier timeframe-experiment instances (ax1m, ax5m, ax15m, ax30m, ax1h, ax5m-bn, ax15m-bn, ax1m-bn) and the owner test bots (btcusd-testboi, test-robot-deplo, test-btc-eurusd, test-ct-btcusd, btc-autotrade, portfoliodashbo) no longer exist as units; their config, logs, journals and unit files are archived in `/root/axioma-archive/<name>-<UTC>/` (the ax5m and ax5m-bn archives are the ones present on disk now; check others with `ls /root/axioma-archive`). `deploy/ctrader-autotrade-{1m,15m,30m,1h,1m-bn,5m-bn}.service` in the repo are old templates, not installed. The autotrade-ctl unit template text still mentions "KQL (data.env_file)" in its comment (`ctrader_autotrade/ops/autotrade_ctl.py` template), which no deployed bot uses.

Keep/drop rule and minimum sample: `docs/EXECUTION_PLAYBOOK.md` §B. Weekly verdict: the Monday scorecard (§3).

**Known data issues in archived journals:** (1) the five original bots were down 2026-11-21 07:18–08:05 UTC after a demo-server disconnect answered by `CANT_ROUTE_REQUEST`; ax5m and ax15m BTCUSD trades from ~07:10 were held ~50 min instead of one bar (closed on restart: +119.8 bp, +55.9 bp) — exclude them from per-trade stats. (2) ax1m trade 58 (2026-11-20 ~17:35, position 699530769) carries another position's P&L from the since-fixed late-fill bug; the real close is unrecorded (§8).
