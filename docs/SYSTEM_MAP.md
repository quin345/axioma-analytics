# System map

**What runs, where it lives, what depends on what — current state only.** History is in
[CHANGELOG.md](CHANGELOG.md). This file is rewritten (not appended) whenever something changes.

Last updated: 2026-12-15 (branch `docs/tick-data-model`: tick data analytics model in `docs/data-model/tick-analytics/`; §6, §7, §10). Before: 2026-12-14 (branch `docs/data-model`: data model documentation set in `docs/data-model/`; §10). Before: 2026-12-12 (branch `feat/vercel-deploy`: the public site made deployable on Vercel, not merged, not deployed; §6, §7, §8). Before that: 2026-12-02 (branch `feat/dual-positions-filter`: Dual Investment positions page filters; §2). Before that: 2026-12-01 (branch `feat/dual-investment-positions`: Dual Investment positions dashboard in admin, merged to `main` as `1b7e4e6`, not deployed; §2). Before that: 2026-12-01 (branch `feat/dual-investment-dedupe-strike`: Dual Investment page option to keep one listing per strike, not merged; §2). Before: 2026-11-28 (branch `feat/bn-extra-streams`: Binance liquidations, trading session, optional 20-level book; not deployed; §4, §6, §7, §8). Before: 2026-11-26 20:50 UTC (gate follow-up: P4 catch-up PASS; qdb-check reads the signal account 48449283; XAUUSD feed silent since 19:30 UTC, collector restarted; the rest as of 2026-11-25 03:35 UTC) (§6, §7, §9: grid + martingale research, gm-v1 merged as `3c8961e`, $500 kill switch variant on branch `research/grid-killswitch`; the rest as of 2026-11-24 23:03 UTC)

Basis: `main` at `8c43ed9`; live checks (systemctl, docker, `/etc/cron.d`, NATS monitor, QuestDB `SELECT`) at 2026-11-24 23:00 UTC. Items that could not be checked from this host are listed under "Unverified" at the end of §9.

---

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
| `axioma-admin` | Admin app (cTrader ID login, `/admin/collectors`, `/admin/status`, `/admin/deploy`, `/admin/catalog`, `/admin/research`; on branch `feat/dual-investment-dedupe-strike`, not merged: `/admin/dual-investment` and `/admin/dual-investment/positions` (read-only; the positions page shows this account's Binance Dual Investment positions with totals by status / coin, estimated interest, and Refresh; module `admin_app/dual_positions.py`, merged to `main` as `1b7e4e6`, live after the next `axioma-admin` restart; APR x100, exercise outcome and realised interest columns; filters on status, type, invest and target coins, and exercised, as query params on `/admin/dual-investment/positions`, on branch `feat/dual-positions-filter`), `/admin/dual-investment`, read-only Binance Dual Investment APR ranking with multi-select filters (repeated `optionType`, `invest`, `target`; plus `minapr`, `tenor`, `dedupe=1` = one listing per strike, applied to the cached result), every listing ranked (all pages of each query are read), top 10 shown by default or top 100 with `show=top100`, and a Refresh button that fetches only the requests the selected types / invest coins / target coins can match, module `admin_app/dual_investment.py`; the product-list call is signed with `BINANCE_API_KEY` / `BINANCE_API_SECRET` from the environment or the main checkout `.env`), gunicorn 127.0.0.1:8100 (1 worker, 4 threads). Started 2026-11-24 05:59 UTC (after the Start-action commit `68b19b3`). Root helpers installed in `/usr/local/sbin/` and byte-identical to the repo files at `8c43ed9`: `collector-ctl`, `binance-collector-ctl`, `autotrade-ctl` (audit logs `/var/log/axioma/*-ctl.log`) | `admin_app/`, `ctrader_collector/ops/`, `binance_collector/ops/`, `ctrader_autotrade/ops/` | token store, unit/env files via the helpers | |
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

## 6. Workstreams

All rows below are merged into `main` unless stated. "Deployed" means the code runs on this host now.

| Workstream | Question / goal | Status | Next step |
|---|---|---|---|
| Binance collector | Keep live Binance L2 + trades | done; Rust `bn-collector` running | — |
| Research timeframes | 15m/30m/1h screens | done; no tradeable edge, 1h too thin | — |
| Lead-lag study | Does Binance lead the CFD? | done: **no tradeable lead** | rerun on live icmarketssc ~2026-12-04 |
| 1m Binance factors | Binance factors for the 1m bot | done: no factor helps entry; B8 (activity→vol) confirmed | live rerun ~2026-12-12 |
| Binance 5-minute screen | 21 pre-registered hypotheses on 5 min bars (`research/binance5m/`) | **Run 2026-12-11: powered; verdicts NOT VALID.** The block-IC statistic (`pipeline/screen.py`) fails a random-walk null: `range_reversal_1h` and `reversal_5m` keep their IC (0.25, 0.10) on random prices, and pooled holdout IC is about zero for the three "confirmed" hypotheses. No hypothesis is supported. Findings: `docs/findings-bn5m-screen.md`. Any new screen needs a new pre-registration and a null gate | none; revisit only with a new pre-registered design |
| Wide Binance hypotheses | 59 pre-registered hypotheses (`research/binance_wide/`) | done: Binance predicts next-minute CFD activity and volatility, not direction | sealed confirmation `confirm.py --seal confirm_v1.json` / `confirm_v2.json` on or after **2027-01-08** |
| 1m strategy factory | Per symbol (XAUUSDT, BTCUSDT, ETHUSDT): 20 pre-registered hypotheses → top 3 → strategy artifacts (`research/strategy_factory/`) | one real run per symbol, all with research verdict NOT DEPLOYABLE (net after costs XAUUSDT-rng60-rev1 -1.16 bp CFD, BTCUSDT-rev1-rng60 -0.33 bp CFD, ETHUSDT-rev1-rng60 -8.11 bp Binance) | collector-L2 and BTCUSD-CFD hypotheses refused until 70 valid days (about 2027-01-30); forward window (2026-11-20 on) sealed |
| 2R take-profit study | Does a take-profit at 2 x the stop help the bot templates? (`research/strategy_factory`, `research/output/tp2r_backtest.md`) | done, merged (`1430876`): lowers net per trade on BTCUSD / XAUUSD / ETHUSD templates | — |
| Grid + martingale, no stop (research only) | Aggressive two-sided grid with martingale sizing and no stop loss on XAUUSD, BTCUSD, ETHUSD (`research/grid_martingale/`, pre-registration gm-v1; cards `research/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-martingale/`, card.md + results.json only, no strategy.toml, so not in the deploy catalog) | done, merged into `main` (`3c8961e`): no claimable edge on any symbol; headline held-out BTCUSD and ETHUSD accounts ruined, XAUUSD +6.4 % (max DD 3.8 %) with 20 % bootstrap 90-day ruin | RESEARCH ONLY, demo-only at most, never live |
| Grid + martingale with a $500 kill switch (research only) | Same grid, account kill switch at equity <= 9,500 USD (flatten, cancel, stop); spacing / factor re-picked on in-sample (`research/grid_martingale/killswitch.py`, PREREGISTRATION.md addendum A; cards `research/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-killswitch500/`, card.md + results.json only, not in the deploy catalog) | done on branch `research/grid-killswitch` (not merged): no claimable edge on any symbol; held-out XAUUSD -0.6 % (switch never fired), BTCUSD -5.5 % and ETHUSD -5.0 % (switch fired 2026-08-19 / 09-11); worst realised loss 934 USD (BTCUSD, closing cost on a 50 bp / x1.6 book) | RESEARCH ONLY, NOT deployed; merge is the owner's call |
| Autotrade optional take-profit | `[strategy] take_profit_k` (absent/0 = off; 0.5..10 when set): entry orders also carry `relativeTakeProfit = max(round(k x relativeStopLoss), broker tpDistance)`; while set a broker-side close is journalled `broker_close` | **merged into `main` (`d0d6c4f`)**; branch `feat/autotrade-take-profit` is contained in `main`. Off by default, no running config sets it, not on the deploy form. Untested against the broker (live `tpDistance` values, acceptance of every computed value) | first use on one demo bot by hand-editing its config, then check the first `broker_close` rows |
| cTrader stream identity (broker, account, symbol_id) | A collected stream is the triple everywhere; any account with a token file can be collected | **merged into `main` (`0d00cd3`, with `e29f60f` and `f37845e`)** and deployed: host overlay migrated (all 8 entries carry `broker`), `collector-ctl` installed and identical to the repo, `axioma` restarted 05:09 and `axioma-admin` 05:59 UTC on 2026-11-24 | — |
| Admin autotrade Start action | Start for stopped bots; broker-symbol signal label on the deploy page | merged as `68b19b3` (via `fix/rebase-autotrade-start`); deployed (`autotrade-ctl` identical to repo, `axioma-admin` restarted after it). `feat/autotrade-start` (`500805a`) is the pre-rebase copy of the same change, not an ancestor of `main` | delete the branch |
| Strategy artifacts | Research outputs as deployable `strategy.toml` artifacts with owner overrides (`docs/STRATEGY_ARTIFACTS.md`) | done, deployed: deploy page lists all catalog strategies, each DEPLOYABLE with the research verdict and bot gaps beside it (information only) | — |
| Unified cTrader ID login | One login per cTrader ID adds every account it grants; one shared token pair per ID | done, deployed; two cTrader IDs logged in (6 accounts) | — |
| Collector controls (both venues) | `/admin/collectors` Stop / Start / Remove / Add for cTrader and Binance collectors (`collector-ctl`, `binance-collector-ctl`); stop/remove refused while a running bot takes its signal from that collector (`admin_app/collector_guard.py`) | done, deployed | — |
| Admin collector status page | Read-only collector health on `/admin/collectors` | done, deployed | — |
| cTrader tick backfill | XAUUSD ticks back to 2025-12-11 → Fabric `market.ct_tick` | done; topped up daily 03:23 UTC | — |
| Execution journal / analysis | Broker timestamps, latency, reject codes; trade warehouse, cost decomposition, playbook | done: 5-min sync + Monday scorecard (§3) | first lever experiment (§8) |
| Late-fill fix, transient broker errors | Never leave an own position untracked; retry transient broker auth errors with backoff (give up after 30 min, exit 4) | merged; live in the code the 7 bots run | watch risk events `late_fill` / `untracked_*` and `broker_transient` |
| Fabric research dump (P1) | All research data → Fabric SQL `axioma-research`, verified per day | done to 2026-11-21 13:00 UTC (34 tables, ≈ 405 M rows, ≈ 16 GB at that time); later data via the shipper, export_flat, sync and backfill. Manual loader `nice -n 10 venv/bin/python -m tools.fabric_sink load --workers 2` then `verify` | — |
| Platform P0 verify | Unknowns U1–U6 | done (`docs/DATA_PLATFORM.md` §9): CCI tables don't mirror → all Fabric tables PK rowstore; capacity is a **trial**; QuestDB TTL evicts on commit only → backstop job | owner UI checks (§8) |
| Platform P2 bus | NATS JetStream + `dataplane/` | gate passed (1.2 M msgs at 10 k/s, 0 loss) | — |
| Platform P3/P5 Binance and cTrader via bus | Collectors publish to the bus only | P3 cut over 2026-11-21; P5 cut over 2026-11-23 (the bus is the only cTrader path). `check_p5` kept as a tool | — |
| Platform P4 Fabric shipper | `dataplane-fabric-shipper` | running, 0 pending on both durables | gate: `python -m dataplane.check_p4 --hours 72` |
| Platform P6 bots on QuestDB | `[data] source = questdb` / `questdb_binance`, `[signal]` per symbol | all 7 bots use it | watch `data_source` / `qdb_stale` / `qdb_gap` risk events |
| Platform P7 trading, backfill, research loaders, bars + webapp | Fabric `trading.*`, `market.ct_tick`, `research/common/fabric.py`, export_flat dual sink, webapp platform source | done; **follow-up:** the research Kusto readers and pinned 48664595 streams in §4 | repoint to `market.ct_depth` 48449283 |
| Platform P8 status | data-platform sections in `webapp/status.py` | done | `webapp/status.py` still has to list `dataplane-ct-writer` and the `ct_writer` durable (unverified: `grep -n ct_writer webapp/status.py`) |
| Platform P9 QuestDB hot store | 47 h HOUR TTL, `dataplane-qdb-retention.timer`; `ct_tick`/`ct_backfill_log` Fabric only | done; `_old` rollback copies dropped 2026-11-22 | bots fine for a week (to 2026-11-28) |
| Platform P10 Eventhouse | owner decision 2026-11-23: retire | decided; items still present; readers in §4 | final OK to delete (§8) |
| Rust data path | `bn-collector`, `ct-collector`, `bn-qdb-writer` (Binance + cTrader modes) | all deployed (Binance 2026-11-23, cTrader 2026-11-24 00:14–00:17 UTC); runbook `rust/bn-qdb-writer/README.md`; Rust ct-collector not yet verified against the live broker over a long run (TLS handshake, heartbeats, token rejection checked only with a fake server) | watch `bus stats`, `ct_depth` rows; done 2026-11-25: `p9.writer_of` names `dataplane-ct-writer` for ct_* swaps (9da0f66). Still open before removing the Python path: `dataplane/streams.py` still provisions `MD_CTRADER/qdb_writer` (kept on purpose: rollback path) |
| Binance extra streams | bn-collector: `<sym>@forceOrder` (all instances) -> `md.binance.forceorder.<SYMBOL>` / `bn_force_order`; `tradingSession` (`BN_TRADING_SESSION=1`, one instance: XAUUSDT) -> `md.binance.trading_session.<MARKET>` / `bn_trading_session` (changes only, writer side); `BOOK_LEVELS_STORED` 6..20 -> `md.binance.book_l20.<SYMBOL>` / `bn_book_l20` (default 5 = off, previous output). bn-qdb-writer writes the three tables; the fabric-shipper acks and skips the three types (`fabric_shipper.NOT_SHIPPED_YET`) until their Fabric tables exist | code + tests on branch `feat/bn-extra-streams`, not deployed | deploy (writer, shipper, then collectors); create Fabric `market.bn_force_order` / `bn_trading_session` / `bn_book_l20` and ship them |
| Data platform redesign | QuestDB hot, Fabric permanent, streams written once, fanned out | designed in `docs/DATA_PLATFORM.md`; D1–D10 approved 2026-11-21 | — |
| Vercel hosting of the public site | The VM budget has run out: serve the landing page, login, terminal and API from Vercel (Hobby) instead (`vercel.json`, `api/index.py`, README "Deploying to Vercel") | on branch `feat/vercel-deploy`, not merged, not deployed. Landing static; Flask as one Python function; data from Fabric `market.*` only (no QuestDB, no new data once the VM is off); SQLite in `/tmp` | owner review; create the Vercel project and set its environment variables; move DNS |
| Tick analytics data model | Requirements, conceptual, logical, physical, data flow and quality documents for the tick data analytics only (cTrader depth, spot, historical ticks to the terminal panels): `docs/data-model/tick-analytics/` (`README.md`, `01-REQUIREMENTS.md` to `06-QUALITY-AND-ISSUES.md`) | on branch `docs/tick-data-model` (based on `docs/data-model`), uncommitted, not merged; docs only | review; merge after `docs/data-model`; issues in `06-QUALITY-AND-ISSUES.md` (stale `/etc/cron.d/axioma-ctrader-backfill` comment, `valid` flag constant, VAP jobs not installed) are recorded, not fixed |
| Docs | This map + changelog | keep current | — |

## 7. Branches and merge order

`main` (`8c43ed9`, 2026-11-24 10:00 UTC) is what runs on this host. Everything listed in §6 as merged is an ancestor of `main`, including `feat/autotrade-take-profit`, `fix/ctrader-stream-names`, `feat/ctrader-broker-account-keys`, `fix/rebase-autotrade-start`, `feat/rust-ct-writer`, `feat/rust-ctrader-collector`.

Branches not merged into `main` (`git log main..<branch>`):

| Branch | Content | Action |
|---|---|---|
| `chore/docs-system-map` | one commit (`d995724`): changelog entry on the gate review after 48 h open market (not passed) and owner decisions; no `SYSTEM_MAP.md` change | merge or rebase onto `main` (changelog only) |
| `docs/data-model` | data model documentation set `docs/data-model/` (conceptual, logical, physical, generated catalog); `docs/SYSTEM_MAP.md` and `docs/CHANGELOG.md` entries of 2026-12-14 | review, merge (docs only) |
| `docs/tick-data-model` | based on `docs/data-model`: tick analytics model `docs/data-model/tick-analytics/` (7 files), one clarifying note in `docs/data-model/PHYSICAL.md`, a row in `docs/data-model/README.md`, this map and the changelog; uncommitted | review; merge after `docs/data-model` (docs only) |
| `feat/autotrade-start` | `500805a`, the pre-rebase copy of `68b19b3` which is already in `main` | delete |
| `feat/bn-extra-streams` | Binance liquidations (`forceOrder`), trading session (`BN_TRADING_SESSION`), optional top-20 book (`BOOK_LEVELS_STORED`): bn-collector, bn-qdb-writer, dataplane types/schemas/goldens/rows/DDL, p9, shipper skip list, docs | review, merge, then deploy in the order of `rust/bn-collector/README.md` (writer first) |
| `feat/vercel-deploy` | Vercel deployment: `vercel.json`, `.vercelignore`, `api/index.py`, `api/requirements.txt`; `KUSTO_*` optional with `WEBAPP_RAW_SOURCE=platform` (`webapp/config.py`, `webapp/app.py`); Fabric settings read from the environment when there is no `.env` (`tools/fabric_sink/config.py`); README section | review, merge; VM behaviour unchanged |
| `research/grid-killswitch` | $500 kill switch in the grid engine (`Params.kill_loss_usd`, default off = gm-v1 bit for bit), `killswitch.py`, `card_ks.py`, tests, PREREGISTRATION.md addendum A, three research-only cards `*-grid-killswitch500`, docs | review; merge only if the owner wants the cards in the repo (nothing deploys from it) |

Merged and no longer needed (still exist as branches or worktrees, listed by `git branch` / `git worktree list`): `feat/autotrade-take-profit`, `fix/ctrader-stream-names`, `feat/ctrader-broker-account-keys`, `fix/rebase-autotrade-start`, `research/grid-martingale`, and the `worktree-agent-*` branches that point into `main`. Two `worktree-bridge-cse_*` worktrees (`91079eb`) predate this work. Next merge order: none pending besides the rows above.

## 8. Open decisions

| Decision | Options | Decided by | When |
|---|---|---|---|
| Run collectors as a non-root user | collectors run as root and read token files in a directory the `axioma` user controls | owner / architect | any time |
| **Delete the Eventhouse / Eventstream (P10)** | `agg_dom` history is fully in `market.ct_depth`; first repoint the remaining Kusto readers (§4: scorecard quotes, research leadlag/binance1m/strategy_factory, build_vap, check tools), then delete in the Fabric UI | owner | after the follow-ups |
| **Scorecard quote reference** | `scorecard` defaults to `--quotes kusto`, reading `agg_dom` of the execution account 48664595 (no rows since the cutover). Options: a `market.ct_depth` quote source keyed to 48449283, or `--quotes none` in the Monday cron line | owner / implementer | before the next Monday scorecard (2026-11-30) |
| **Fabric tables for the new Binance types** | `market.bn_force_order` / `market.bn_trading_session` / `market.bn_book_l20` are not created; until they are, the shipper skips (and acks) those messages, so liquidations live only in QuestDB (TTL 47 h) and the MD_BINANCE stream (72 h, less at its cap). The retention backstop and the P9 coverage check name `market.*` for them and report failures while the Fabric tables are missing (temporary override: `QDB_RETENTION_COVERAGE=bn_force_order=none,...`) | owner / architect | within 47 h of the deploy, or accept losing older liquidations |
| **MD_BINANCE cap** | stream is at its 200 GiB cap (214.7 GB used) so the limit discards the oldest messages; raise the cap (disk has 455 GB free) or accept the 72 h window being shorter | owner | open |
| **Data behind the terminal on Vercel** | With the VM off, nothing collects new data. Options: (a) `MAINTENANCE_MODE=1` (holding page, free); (b) Fabric history only (needs the Fabric capacity, a trial, see below); (c) keep a small host for QuestDB + collectors and set `QUESTDB_URL` | owner | before switching DNS to Vercel |
| **Production migration** | plan in `docs/MIGRATION_PLAN.md` (M1 to M6) | owner | before phase 0 |
| **Fabric capacity is a trial** | buy an F SKU and move workspace `prod_axioma` before the trial ends (likely ~2027-01-16, see Unverified) | owner | before 2027-01-08 |
| Eventstream UI checks | in `dom_stream` → Add destination: is "SQL database" offered? Is the Activator `My activator` used by any rule — if not, remove it | owner | any time |
| Embeddings API for `research/embeddings` | set a working `EMBEDDINGS_BASE_URL` / `EMBEDDINGS_API_KEY` in `.env` | owner | when embeddings research resumes |
| Keep or drop each bot timeframe / bot | CONTINUE / DROP / NEED MORE DATA per the playbook rule | weekly scorecard | once each bot has its minimum sample |
| First execution experiment | `stop_k` 4 → 3: phase 1 free replay on journal trades; phase 2 twin instance only if phase 1 passes (playbook §A) | playbook rule | open |
| Wire any Binance factor into a bot | candidates for sizing / stops / spread guard only (activity → vol, OI change → vol) | sealed confirmation | 2027-01-08 |
| Correct ax1m trade 58 | needs broker deal history for position 699530769 | owner | open |
| One-bar rollover backstop | `execution.py` HOLD branch re-arms the exit backstop with a ms value where seconds are expected (backstop ~1000x late after a rollover); a one-line fix changes running-bot behaviour only in the failure path | owner | with the next bot restart |
| Local receive time in cTrader collector | add `recv_ts` (changes the `agg_dom` contract) | owner | open |

## 9. Key findings in force

- Binance XAUUSDT and the XAUUSD CFD carry one price; sub-second offsets are at the broker-clock noise floor. No Binance factor makes the 1m bot's entry profitable.
- Binance activity (volume, trade count, |OI change|) predicts the next minute's CFD quote rate and realised vol (validation t 7–30); no direction effect survives the ~0.2 bp icmarketssc round trip; the CFD reopens at the perp price after closures (weekend beta 0.95) with no tradeable drift after.
- The 1m bot's base signal loses ≈ −0.8 to −1.05 bp per trade after costs in simulation.
- Screens on 15m/30m agree in sign with 5m/1m (reversal / POC reversion) but no edge survives costs; 1h has too few blocks.
- Execution (first live day, archived ax bots): controllable costs ≈ −1.4 bp/trade (entry delay −0.42, spread −0.50, slippage −0.23, commission −0.44) against a per-trade sd of 25–50 bp; levers are worth ≤ ~1 bp each and need paired tests. Maker entry/exit lose to adverse selection in replay.
- A cTrader symbol id is per broker and account: a stream name is only valid for its own (broker, account, symbol_id). A legacy overlay entry without `broker` names nothing and blocks `collector-ctl` writes; the host overlay has none.
- The collected feed is account 48449283 (live host) since 2026-11-23; the bots trade DEMO 48664595. Both carry the same quotes: 10 s bucket mids differ by mean +0.002 bp (XAUUSD) / +0.006 bp (BTCUSD), sd 0.28 / 0.57 bp; the demo feed is a throttled copy with about half the depth events.
- The bot's Binance 1m bars (10 s mids) reproduce the factory's archive-kline reversal_1m almost exactly (z corr ≥ 0.9998) but not range_reversal_60m (z corr 0.84 XAUUSDT, 0.98–0.99 BTC/ETH); see `docs/STRATEGY_ARTIFACTS.md`.
- A take-profit at 2 x the stop distance lowers net per trade on the BTCUSD / XAUUSD / ETHUSD bot templates (-0.18 to -0.36 bp/trade; ETHUSD not significant); US500 untested. `research/output/tp2r_backtest.md`.
- A two-sided grid with martingale sizing and no stop loss (1 % base, 10,000 USD account, Binance perp costs and funding) is ruined by one-way moves of roughly 10-15 % without a retracement: on the held-out window 2026-08-02 .. 11-19 the in-sample-chosen BTCUSD (100 bp, x2) and ETHUSD (100 bp, x1.6) accounts were liquidated (2026-08-21, 2026-11-08), 60 % / 15 % of daily BTCUSD / ETHUSD starts were ruined within 30 days; XAUUSD survived (+6.4 %, max DD 3.8 %) but 20 % of its bootstrap 90-day paths were ruined. Most in-sample cells were ruined too (9-10 of 15). `research/strategy_catalog/*-grid-martingale/card.md`.
- A $500 account kill switch on the same grid (stop at equity <= 9,500 USD, re-picked on in-sample) bounds the loss but does not make it profitable: held-out XAUUSD 400 bp / x1.3 -0.6 % (never fired), BTCUSD 50 bp / x1.6 -5.5 % (fired day 17.6, realised 550 USD), ETHUSD 400 bp / x1.3 -5.0 % (fired day 40.6, realised 503 USD); 100 % of held-out BTCUSD and ETHUSD 90-day rolling starts hit the switch. On Binance perp 1m bars the overshoot beyond 500 USD comes almost entirely from the cost of closing the gross position (up to 434 USD on a 535,000 USD BTCUSD book), not from price gaps (largest at-fire excess 30 USD, from fill costs); checking only once a minute raised one in-sample BTCUSD loss to 2,029 USD. `research/strategy_catalog/*-grid-killswitch500/card.md`.
- `MD_BINANCE` is at its byte cap and the limit discards the oldest messages (§2, §8).

**Unverified (not checkable from this host or not re-checked in this pass; the command that would verify each):**

- Fabric trial end date (~2027-01-16) and CU headroom: Fabric portal → Account manager / Capacity Metrics app.
- Fabric row counts and sizes (34 tables, ≈ 405 M rows, ≈ 16 GB as of 2026-11-21) and that every `agg_dom` stream-day is in `market.ct_depth`: `python -m dataplane.tools.ct_depth_history --verify-only` (the tool named in the changelog; confirm the module path with `ls dataplane/tools`).
- Eventhouse/Eventstream items still exist and Activator usage: Fabric portal.
- `nginx` is running: `systemctl is-active nginx`.
- The 7 bots run code older than `d0d6c4f` (take-profit): compare each unit's start time (§5) with `git log -1 --format=%cd main -- ctrader_autotrade/autotrade`.
- Which bot archives exist in `/root/axioma-archive`: `ls /root/axioma-archive` (only 21 entries were looked at, shown partially).
- `webapp/status.py` knows `dataplane-ct-writer` / `ct_writer` (merged 9fd0326, 2026-11-25).
- Rust `ct-collector` behaviour against the live broker over days: watch `bus stats` and `ct_depth` row rates.
- Owner decisions dated before this pass (P10 retire, 47 h retention, strategy factory forward window): taken from `docs/CHANGELOG.md`, not re-verified.

## 10. Where to look

| Topic | Doc |
|---|---|
| Autotrader design / operations | `ctrader_autotrade/DESIGN.md`, `ctrader_autotrade/README.md` |
| Execution levers, timeframe keep/drop rule, experiment log | `docs/EXECUTION_PLAYBOOK.md` |
| Trade warehouse and scorecard | `tools/trade_warehouse/README.md` |
| Flat export | `docs/flat-export.md` |
| Status page | `docs/system-status.md` |
| Research pipeline | `research/README.md` |
| 1-minute strategy factory and catalog | `research/strategy_factory/README.md`, `research/strategy_factory/PREREGISTRATION.md`, `docs/STRATEGY_FACTORY_DATA.md`, `research/strategy_catalog/INDEX.md` |
| Strategy artifacts (format, origin, overrides), the bot's strategy-role keys | `docs/STRATEGY_ARTIFACTS.md`, `ctrader_autotrade/autotrade/roles.py`, `ctrader_autotrade/ops/deploy_catalog.py` |
| Binance collector | `binance_collector/README.md`, `binance_collector/SCHEMA.md`, `rust/bn-collector/` |
| Rust writer / cutover runbook | `rust/bn-qdb-writer/README.md` |
| Lead-lag / Binance factors | `research/leadlag/INTERPRETATION.md`, `research/binance1m/FINDINGS.md`, `research/binance_wide/FINDINGS.md`, `research/binance_wide/PREREGISTRATION.md` |
| Historical cTrader ticks | `tools/ctrader_backfill/README.md` |
| Data platform design and migration plan | `docs/DATA_PLATFORM.md`, `docs/MIGRATION_PLAN.md` |
| Data model (conceptual, logical, physical; generated table catalog) | `docs/data-model/README.md`, `tools/datamodel/gen_physical.py` |
| Tick data analytics model (requirements to flows and quality) | `docs/data-model/tick-analytics/README.md` |
| Add/remove collector symbols, stop a bot, change a bot's symbol | `docs/OPERATIONS.md` |
| Working rules | `CLAUDE.md` |
