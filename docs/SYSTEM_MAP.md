# System map

**What runs, where it lives, what depends on what — current state only.** History is in
[CHANGELOG.md](CHANGELOG.md). This file is rewritten (not appended) whenever something changes.

Last updated: 2026-11-23 12:50 UTC

---

## 1. At a glance

```mermaid
flowchart LR
  subgraph Brokers["cTrader (collected feed)"]
    ICM[icmarketssc 48449283 live login<br/>XAUUSD 41, BTCUSD 114]
  end
  subgraph Binance["Binance USD-M futures"]
    BN[XAUUSDT · XAUTUSDT<br/>BTCUSDT · ETHUSDT]
  end
  DEMO[cTrader DEMO 48664595<br/>icmarketssc, hedged: execution only]

  ICM -->|ctrader-collector@ SINK=bus| BUS[(NATS JetStream)]
  BN -->|binance-collector@ SINK=bus| BUS
  BUS -->|qdb-writer| QDB[(QuestDB 47 h<br/>ct_depth ct_spot bn_*)]
  BUS -->|fabric-shipper| FAB[(Fabric SQL<br/>market.* bars.* trading.*)]
  QDB -->|export_flat cron| SQL[(SQLite axioma.db<br/>metrics_1m…1h)]
  QDB -->|10 s buckets, signal 48449283| BOT[autotrade instances<br/>deploy-page bots (2 test bots)]
  BOT -->|orders| DEMO
  BOT --> JRN[(journals<br/>state/*/autotrade.db)]
  JRN -->|trades-report cron| REP[reports/*.json] --> WEB[webapp /analytics /status]
  QDB --> WEB
  FAB --> WEB
  SQL --> RES[research/]
  FAB --> RES
  KQL[(Kusto agg_dom<br/>history only, no new rows)] -.-> RES
```

## 2. Running services

| Service | What it does | Code | Writes to | Status |
|---|---|---|---|---|
| `ctrader-collector@icmarketssc-48449283-{XAUUSD,BTCUSD}` | Live depth and spots of account 48449283 (icmarketssc, live login; symbol ids 41 and 114), **bus only** (`SINK=bus`); since 2026-11-23 the **only collected cTrader account** (owner decision). Access token: from the account store `/etc/axioma/tokens/accounts/48449283.json` (since 2026-11-23 05:48/05:49 UTC; fingerprint 4618c1368a3ce197, expires 2026-12-22, refreshed by the timer at < 72 h); exits and restarts on token invalidation | `/root/axioma-analytics/ctrader_collector/` (vendored; same code as `/root/data-mining-project/collector/`) | QuestDB `ct_depth`/`ct_spot`; Fabric `market.ct_depth` | running since 2026-11-22 05:51 |
| `ctrader-collector@icmarketssc-48664595-{XAUUSD,BTCUSD}` | DEMO account feed (was `SINK=both`: Event Hub → Kusto `agg_dom` and the bus) | same | — | **stopped and disabled 2026-11-23** (cutover runbook); env files kept (the tick backfill uses the XAUUSD one); streams marked `retired` in `deploy/ctrader_streams.toml` |
| `binance-collector@{XAUUSDT,XAUTUSDT,BTCUSDT,ETHUSDT}` (XAGUSDT, PAXGUSDT stopped and disabled 2026-11-21; their history stays in Fabric) | top 5 book levels, top of book, trades, mark/index/funding (BTCUSDT and ETHUSDT: `CPUQuota=150%` drop-in, others 50%) | `binance_collector/` | the bus only (`SINK=bus`, since 2026-11-21 18:13) | running; managed by hand (OPERATIONS.md section 1) until `feat/collector-controls` is merged and `binance-collector-ctl` installed, then from `/admin/collectors` |
| `nats` (docker) | Local event bus, NATS JetStream 2.15.2, 127.0.0.1:4222 (monitor 8222); streams MD_CTRADER, MD_BINANCE (72 h / 150 GB), OPS, TR; `max_file_store` 200 GB, consumers qdb_writer, fabric_shipper (the never-used `es_forwarder` durable is retired: deleted by hand, OPERATIONS.md section 5) | `dataplane/`, `deploy/nats/` (conf in `/etc/nats/`) | `/var/lib/nats` | running |
| `dataplane-qdb-writer` | Bus → QuestDB writer: writes `bn_*` (P3 cutover 2026-11-21 18:13; `TABLE_SUFFIX=` in `/etc/dataplane/qdb-writer.env`), gap log `dp_gap`, visibility `dp_visibility`; linger batching (`QDB_LINGER_MS` 150); `Nice=0` drop-in (live path wins over batch work) | `dataplane/qdb_writer.py` | QuestDB | running |
| `dataplane-fabric-shipper` | Bus (MD_BINANCE, OPS, MD_CTRADER via `SHIP_STREAMS` in `/etc/dataplane/fabric-shipper.env`) → Fabric SQL `market.*`, 60 s batches, ack after copy, progress in `meta.ship_offset`; also ships the legacy `bn_depth_update`/`bn_book_l2` messages; `Nice=19` drop-in | `dataplane/fabric_shipper.py` | Fabric `axioma-research` | running since 2026-11-21 13:56 (backlog caught up) |
| `questdb` (docker) | Local time-series DB, 127.0.0.1:9000/8812/9009 | image `questdb/questdb:10.1.0` | `/var/lib/questdb` | running |
| `ctrader-autotrade-test-btc-eurusd` (test-btc-eurusd) | owner test bot from the deploy page (2026-11-23 08:33): 1m, trades EURUSD on 48664595, signal Binance BTCUSDT (`questdb_binance`) | `config.test-btc-eurusd.toml` (untracked) | `state/test-btc-eurusd/` | running |
| `ctrader-autotrade-test-ct-btcusd` (test-ct-btcusd) | owner test bot from the deploy page (2026-11-23 08:38): 1m, trades BTCUSD on 48664595, signal cTrader 48449283/114 (`questdb`) | `config.test-ct-btcusd.toml` (untracked) | `state/test-ct-btcusd/` | running |
| `axioma` | Flask webapp (terminal with real dropdown instrument and asset-class selectors (grouped by venue, broker · account shown) and two venues: cTrader and **Binance USD-M** (BTCUSDT, ETHUSDT, XAUUSDT, XAUTUSDT; XAGUSDT/PAXGUSDT historical) from QuestDB `bn_*` ≤ 47 h and Fabric `market.bn_*` older, `/api/compare` cross-venue basis for BTCUSDT↔BTCUSD and XAUUSDT↔XAUUSD; `WEBAPP_BINANCE`, `WEBAPP_BINANCE_FABRIC`), /analytics, /status (collector names and retired marks also come from the streams files `deploy/ctrader_streams.toml` + overlay `/etc/axioma/ctrader_streams.local.toml`, so admin-made collectors show named and stopped ones n/a; deployed 2026-11-23) incl. data-platform sections bus, qdb_writer, binance_collectors, fabric_shipper, qdb_retention, fabric; cTrader reads **never touch Kusto**: `WEBAPP_RAW_SOURCE=platform` = QuestDB `ct_depth` ≤ 47 h + Fabric `market.ct_depth` (instrument list, series, book, ticks, activity, VAP, status stream freshness); drop-ins `axioma.service.d/fabric.conf` (`FABRIC_SERVER`/`FABRIC_DATABASE`) and `raw-source.conf` (`WEBAPP_RAW_SOURCE=platform`, installed at the cutover)) | `webapp/` | — | running |
| `nginx` | Reverse proxy | — | — | running |

All services run from the **main checkout** `/root/axioma-analytics` (never from a worktree).

## 3. Scheduled jobs

| Schedule (UTC) | Job | File |
|---|---|---|
| every 1 / 5 / 15 / 30 / 60 min | `export_flat.py --timeframe {1m,5m,15m,30m,1h}` QuestDB `ct_depth` (`EXPORT_FLAT_SOURCE=questdb`; every collected stream, i.e. 48449283/41 and /114) → SQLite **and** Fabric `bars.*` (`EXPORT_FLAT_FABRIC=1`, `FABRIC_SERVER`/`FABRIC_DATABASE` set in the cron file, since the job runs as `axioma` and cannot read `.env`) | `/etc/cron.d/axioma-flat` = `deploy/axioma-flat.cron` |
| 00:20 daily (+ every 2 min `--today`, `/etc/cron.d/axioma-trades-live`) | no job lines left (every bot with a report line was deleted 2026-11-23; deploy-page bots have no report cron yet) | `/etc/cron.d/axioma-trades-report` = `deploy/axioma-trades-report.cron` |
| every 5 min | `python -m tools.trade_warehouse sync`: all journals → QuestDB `at_*` and Fabric `trading.*` (`TW_FABRIC=0` turns Fabric off) | `/etc/cron.d/axioma-trade-warehouse` = `deploy/axioma-trade-warehouse.cron` |
| Monday 06:00 | `python -m tools.trade_warehouse scorecard --source fabric` → `/var/log/axioma/execution-scorecard.log` | same file |
| 03:23 daily | `tools/ctrader_backfill/run_all.sh` for the last 7 days → Fabric `market.ct_tick` and QuestDB `ct_tick` (`BACKFILL_QDB=0` / `BACKFILL_FABRIC=0` switch a target off), icmarketssc 48449283 XAUUSD (live host; its collector env file for app credentials, access token from the account store; read-only Open API, one connection; runs as root) | `/etc/cron.d/axioma-ctrader-backfill` = `deploy/axioma-ctrader-backfill.cron` (+ `.logrotate`) |
| 00:00 daily + up to 1 h random delay | `token-refresh-accounts.timer` (user axioma): `python -m token_refresh --accounts` refreshes every `/etc/axioma/tokens/accounts/<id>.json` pair with less than 72 h left (`admin_app/account_tokens.py` `THRESHOLD_S`, raised from 24 h on `fix/collector-token-store`: runs can be 25 h apart) | `/etc/systemd/system/token-refresh-accounts.timer` = `deploy/token-refresh-accounts.timer` |

## 4. Data stores

| Store | Location | Holds | Written by | Read by |
|---|---|---|---|---|
| Kusto `dom_ctrader` | Fabric Eventhouse (URI in `.env`) | **history only, no new rows since the 2026-11-23 cutover**: `agg_dom` (acgmarkets 49208255/136 2026-11-05 → 11-20, 48449283/114 2026-11-07 → 11-15, 48664595/41 and /10026 2026-11-20 → cutover), `dom_book_snapshot`, `metrics_5m` (no readers); every `agg_dom` row is in Fabric `market.ct_depth` (verified per stream-day) | nothing (Event Hub ingestion stopped with the 48664595 collectors) | no live path; leftover research/tool readers (DATA_PLATFORM.md §13); deletion awaits the owner's final OK |
| SQLite `axioma.db` | `webapp/data/axioma.db` | `metrics_1m/5m/15m/30m/1h` bars | export_flat cron | research screens, webapp |
| QuestDB | `/var/lib/questdb` | `ct_depth` / `ct_spot` (cTrader depth and spots from the bus, account 48449283 since 2026-11-23; HOUR TTL 47 h), `bn_book_ticker`, `bn_agg_trade`, `bn_book_l5` (top 5 levels, a row only when they change; HOUR partitions, TTL 23 h), `bn_depth_snapshot` (top 5 levels per side), `bn_mark_price`, `bn_collector_event` (schema: `binance_collector/SCHEMA.md`); every collected symbol, XAUUSDT included, has this shape: top 5 levels + trades; `bn_depth_update` and `bn_book_l2` are no longer written (old tables age out); `ct_tick` (historical XAUUSD bid/ask ticks, icmarketssc/41 and acgmarkets/136 `XAUUSD.pro`, 2025-12-11 → today (daily top-up), ≈ 202 M rows at 2026-11-20; acgmarkets `agg_dom` stamps lag its ticks by 0.1–0.3 s, join with ≈ 0.3 s tolerance), `ct_backfill_log`; `at_run`, `at_signal`, `at_order`, `at_fill`, `at_trade`, `at_risk_event`, `at_transition`, `at_bar`, `at_schema_version` (every row labelled `instance`, `timeframe`, `run_mode`) | qdb-writer (bus), tick backfill, trade-warehouse sync | bots (`ct_depth`, `bn_book_ticker`), export_flat, webapp, research, scorecard, execution report |
| Autotrade journals | `state/<instance>/autotrade.db` (live bots); the deleted bots' journals (ax5m, ax1m, ax15m, ax30m, ax1h, *-bn) in `/root/axioma-archive/<name>-<UTC>/state/` | runs, signals, orders, fills, trades, risk events, transitions; schema v2 adds broker/local clocks, quotes at decision/send/fill, latency legs, slippage, spread paid, error codes, `runs.instance`, `v_*` views | each bot | trades-report (incl. execution section), analysis |
| Research caches | `research/leadlag/cache`, `research/binance_wide/cache` (2.9 GB), `research/binance1m/cache`, `research/strategy_factory/cache` (new archive downloads: BTCUSDT/ETHUSDT bookDepth, metrics, ETHUSDT klines; Fabric chunk cache) (gitignored) | Binance archive downloads, Kusto pulls | research | research (the Jan 2027 confirmation needs `binance_wide/cache`) |
| Research outputs | `research/output/` (gitignored, regenerable): `screen*`, `leadlag`, `binance1m`, `binance_wide`, `execution`, `strategy_factory` | reports, plots, CSVs | research runs | owner |
| Strategy catalog | `research/strategy_catalog/` (committed): **every strategy artifact** `<name>/strategy.toml` (parameters baked in; origin `research` or `legacy`; deploy status DEPLOYABLE, research verdict, bot gaps); research folders `SYMBOL-strat-name` also hold card.json and card.md, the five legacy artifacts (`poc_reversion_4h-5m/-15m/-30m/-1h`, `poc_reversion_1h-1m`, = today's bots, values unchanged) have no card; `INDEX.md`, `index.json` | strategies, research results, verdicts, deploy artifacts | `research/strategy_factory` runs (card + artifact on every run; `python -m research.strategy_factory artifacts` regenerates them from the cards) | admin deploy page `/admin/catalog` and `/admin/deploy` (code in this branch, live after merge, helper re-install and an admin restart); read-only pages `/admin/research` and `/admin/research/<name>` (card + strategy.toml + link to deploy) |
| Backfill checkpoint | `tools/ctrader_backfill/checkpoint.jsonl` (gitignored) | days already in `ct_tick` | backfill | backfill |
| Account token store | `/etc/axioma/tokens/accounts/<ctidTraderAccountId>.json` (axioma 0600; `.lock`, `.prev`, `.status.json` beside it); on `feat/ctid-login` (pending merge) also token-free cTrader ID records `/etc/axioma/tokens/ctids/<userId>.json` (label, last login, accounts listed) and two new account fields `ctid_user_id`, `broker_name` | one cTrader token pair per account (48449283 live, 48664595 demo; today two separate pairs, both unassigned to a cTrader ID); after the merge a cTrader ID login writes one shared pair to every account it lists | admin page (cTrader ID login callback), `token-refresh-accounts.timer`, a bot after a rejected token | all bots (`[execution] account = "48664595"` in every `config*.toml`), collectors (read only, at every start), the tick backfill (read only). **The only token copies on the host** (2026-11-23 09:02: static token lines removed from `ctrader_autotrade/.env` and every `/etc/ctrader-collector/*.env`; legacy `collector.json`/`autotrade.json` stores and the `token-refresh-collector`/`-autotrade` units deleted). Forced refresh verified 2026-11-23 08:50 (both accounts refreshed; new pairs expire 2026-12-23 18:50; cTrader did not invalidate the old access tokens; collectors restarted onto the new token 09:00, demo token checked with `autotrade probe`). The refresher needs `/etc/axioma/ctrader-app.env` (`CTRADER_APP_CLIENT_ID`/`_SECRET`) |

**Host capacity (2026-11-21 13:46, after commit batching, with ETHUSDT):** load ≈ 12.5 on 8 cores (was ≈ 20), QuestDB ≈ 4.2 cores (was ≈ 6), CPU pressure ≈ 45 % (was 78 %), ≈ 2.7 k QuestDB commits/min (was ≈ 12 k). Writer visibility 20–280 ms in steady state. The 2-minute stalls came from the BTCUSDT collector being throttled at `CPUQuota=50%` (publisher fell 230 k msgs behind in bursts); fixed by the 150 % drop-in and pipelined acks. Remaining levers: P3 cutover (ends the direct double write, ≈ 45 % of commits); QuestDB log level ERROR + docker log rotation (log ≈ 14 GB/day, 6 GB now; 516 GB free); P9 hourly partitions.

Disk: QuestDB grows ≈ 6–7 GB/day for XAUUSDT plus the three newer symbols; no retention policy yet (§8).

## 5. Autotrade instances

All: one DEMO account (icmarketssc 48664595, hedged; orders, quotes, stops and the spread guard's quote); the five CFD-sourced bots take their **signal from account 48449283** (`[signal]`, `[data] source = "questdb"`, no KQL; since the 2026-11-23 cutover, docs/DATA_SOURCE_TRANSITIONS.md), **daily loss limits off** (information discovery; still on: cumulative kill 500 ccy per instance, 15-loss pause, reject breaker, trade cap, spread guard), symbols XAUUSD + BTCUSD, `entry_z` 1.0, taker entry and exit, `stop_k` 4.0, `grace_s` 2, time exit after one bar. Signal = z-score of `poc_reversion_<POC window>`. The five instances differ **only by timeframe** (and timeframe-scaled limits): they are the timeframe experiment.

**2026-11-23 08:26–08:38 UTC: the owner flattened, stopped and deleted the timeframe-experiment bots from the admin page** (`autotrade-ctl delete`: each moved to `/root/axioma-archive/<name>-<UTC>/` with its config, logs, state (journal) and unit; nothing destroyed). Deleted: ax1m, ax15m, ax30m, ax1h, ax5m-bn, ax15m-bn, ax1m-bn (and earlier btcusd-testboi, 05:14). Their tracked `config.*.toml` files are removed on `feat/delete-default-instance` (pending merge; until then the checkout still has them, no unit runs them); tests read copies in `ctrader_autotrade/tests/fixtures/shipped/`. ax5m is stopped, not deleted; on that branch the helper can delete it (only `config.toml`, the unit and the top-level files of `state/`, `logs/`; names `ax5m` and `axq-poc4h-v1` stay reserved), after merge: re-install `/usr/local/sbin/autotrade-ctl` and restart the admin app.

| Instance | Timeframe | Signal | Trades | Purpose | State |
|---|---|---|---|---|---|
| test-btc-eurusd | 1m | Binance BTCUSDT | EURUSD | owner test | running since 2026-11-23 08:33 |
| test-ct-btcusd | 1m | cTrader 48449283/114 | BTCUSD | owner test | running since 2026-11-23 08:38 |

Keep/drop rule and minimum sample: `docs/EXECUTION_PLAYBOOK.md` §B. Weekly verdict: the Monday scorecard.
Earlier planned verdicts (ax1m, ax5m, ax15m/30m/1h) no longer apply: those bots were deleted 2026-11-23; their journals stay in the archive for the
clear-win / clear-loss rules or the day caps (30 days mean ≤ 0, 60 days below the minimum edge).

**Weekend restart note:** a bot restarted while XAUUSD is closed warms up BTCUSD only (ax1m looks back ~3 h); its XAUUSD features rebuild live after the reopen (~1 h without XAUUSD signals on ax1m).

**Broker outages 2026-11-21:** cTrader demo server `CANT_ROUTE_REQUEST` at 07:18–08:05 and again from 08:41 (still ongoing at 09:15). During the second one three bots exited on `ALREADY_LOGGED_IN` (fixed); all bots now wait out outages with backoff. Positions keep their broker-side stops while disconnected.

**Known data issue (2026-11-21):** all five bots were down 07:18–08:05 UTC after a cTrader demo-server disconnect answered by `CANT_ROUTE_REQUEST`, which the bots treated as a permanent refusal (exit 2, not restarted). ax5m and ax15m BTCUSD trades from ~07:10 were held ~50 min instead of one bar (closed on restart: +119.8 bp, +55.9 bp) — exclude them from per-trade stats. Fix in progress (`fix/transient-broker-errors`).

**Known data issue:** ax1m trade 58 (2026-11-20 ~17:35, position 699530769) carries another position's P&L because of the since-fixed late-fill bug; the real close of 699530769 is unrecorded. Exclude it or correct it from broker deal history.

## 6. Workstreams

| Workstream | Question / goal | Branch (worktree) | Status | Next step |
|---|---|---|---|---|
| Binance collector | Keep live Binance L2 + trades | merged | done, deployed | — |
| Research timeframes | 15m/30m/1h screens (4 h feature windows) | merged | done; no tradeable edge, 1h too thin | — |
| Lead-lag study | Does Binance lead the CFD? | merged | done: **no tradeable lead** | rerun on live icmarketssc ~2026-12-04 |
| 1m Binance factors | Binance factors for the 1m bot | merged | done: **no factor helps entry**; B8 (activity→vol) confirmed | live rerun ~2026-12-12 |
| Binance 5-minute screen | 21 pre-registered hypotheses on 5 min bars of our collector data (BTCUSDT, ETHUSDT, XAUUSDT, XAUTUSDT) | merged (`research/binance5m/`, `run_screen_binance5m.py`) | refuses until 10 full UTC days exist; first valid run 2026-12-02; findings stub `docs/findings-bn5m-screen.md` |
| Wide Binance hypotheses | 59 pre-registered hypotheses, 10 families, 11 months of CFD ticks | merged (`research/binance_wide/`) | done: Binance predicts next-minute CFD **activity and volatility**, not direction; reopen gaps track the perp but nothing tradeable | sealed confirmation `confirm.py --seal confirm_v1.json` / `confirm_v2.json` on or after **2027-01-08** |
| 1m strategy factory | Per symbol (XAUUSDT, BTCUSDT, ETHUSDT): 20 pre-registered hypotheses on 1-minute bars -> top 3 -> strategy `SYMBOL-strat-name` with backtest on Binance taker and cTrader CFD costs -> catalog | merged 2026-11-23 (`research/strategy_factory/`) | phases 1-2 done: pre-registration sf1m-v1.1 locked, framework + 22 tests, data inventory `docs/STRATEGY_FACTORY_DATA.md`; one real run per symbol, all three with research verdict NOT DEPLOYABLE in card.json, deploy status DEPLOYABLE (test net after costs: XAUUSDT-rng60-rev1 -1.16 bp CFD, BTCUSDT-rev1-rng60 -0.33 bp CFD, ETHUSDT-rev1-rng60 -8.11 bp Binance); cards in `research/strategy_catalog/` | collector L2 and BTCUSD-CFD hypotheses refused until 70 valid days (about 2027-01-30); forward window (2026-11-20 on) sealed |
| Strategy artifacts | Research outputs as deployable monoliths with baked-in parameters, deployed at the owner's discretion (own or different parameters); running bots unchanged and still deployable | merged 2026-11-23 | done: optional `[strategy]` role keys in the bot (`autotrade/roles.py`; contract `docs/STRATEGY_ARTIFACTS.md` "Bot keys"); artifact file `strategy.toml` emitted by the factory for every run, the five legacy templates converted to origin `legacy` artifacts (byte-identical rendered configs), one catalog `research/strategy_catalog/`; deploy page lists all 8, each DEPLOYABLE (forward test / discretionary) with the research verdict (research: "no edge after costs"; legacy: "no factory verdict") and bot gaps beside it (information only, never blocking) and lets the owner override any `[strategy]` / `[risk]` / `[kill]` value (validated with the bot's loader, preview shows artifact vs deployed value); the three catalog strategies are NOT DEPLOYABLE, each deployable by choice with one informational journal-only gap | owner: re-install `/usr/local/sbin/autotrade-ctl`, restart `axioma-admin` (`deploy/admin-app/INSTALL.md`); the new deploy page and helper key check are live only after that |
| cTrader tick backfill | XAUUSD ticks back to 2025-12-11 → `ct_tick` | merged (`tools/ctrader_backfill/`) | done; topped up daily at 03:23 UTC | — |
| Bot timeframes | ax15m / ax30m / ax1h demo instances | merged | deployed 2026-11-20 22:54 | collect trades; weekly scorecard |
| Execution journal | Broker timestamps, quotes at send/fill, latency, reject codes | merged | deployed (all five bots on schema v2) | — |
| Execution analysis | Trade warehouse, cost decomposition, playbook, timeframe verdicts | merged (`tools/trade_warehouse/`) | deployed: 5-min sync + Monday scorecard | first lever experiment (§8) |
| Late-fill fix | Never leave an own position untracked (late fill after cancel; several positions at reconcile; periodic safety net) | merged | deployed on all five bots (2026-11-21 03:10 and 03:31, each restarted when flat) | watch risk events `late_fill` / `untracked_*` |
| Docs | This map + changelog | merged | done | keep current |
| Unified cTrader ID login | One login per cTrader ID (id.ctrader.com, Google option via popup) adds every account it grants with demo/live and broker, one shared token pair per ID, several IDs, delete an ID; any account -> autotrade (deploy page preselect) or collector (new root helper `collector-ctl`, streams overlay `/etc/axioma/ctrader_streams.local.toml`) | `feat/ctid-login` (worktree `.claude/worktrees/ctid-login`) | built and tested (admin + collector tests pass); helper security-reviewed and hardened | owner: OK to merge; install collector-ctl + sudoers, restart `axioma-admin`; press "Identify" for 48449283/48664595, then log in once to unify their pairs |
| Collector controls (both venues) | `/admin/collectors` gets per-row Stop (confirm) / Start / Remove (typed name) for cTrader and Binance collectors, lists stopped collectors that still have env files, an "Add Binance collector" form (symbol checked against Binance exchangeInfo, near names suggested) and "Add cTrader collector" links per connected account. New narrow root helper `binance-collector-ctl` (`binance_collector/ops/binance_collector_ctl.py`; fixed env content, flock, log, cap 12, rollback, archive on remove, no network), routes `POST /admin/binance-collectors/new` and `/admin/binance-collectors/<SYMBOL>/<stop/start/remove>`, `GET /admin/api/collectors` (CSRF token, both helpers' listings, connected accounts). Stop/Remove of either venue is refused while a running bot takes its signal from that collector (`admin_app/collector_guard.py`) | `feat/collector-controls` (agent worktree) | built and tested; not merged, not installed | owner/main session: review, merge, install the helper + sudoers per `deploy/admin-app/INSTALL.md` "Binance collector control", restart `axioma-admin` |
| Admin collector status page | Read-only `/admin/collectors`
 (`admin_app/static/collectors.html`): health of every cTrader depth collector and Binance collector, worst first, from the same `/admin/api/status` JSON as `/admin/status`; linked from the dashboard and the status page | merged 2026-11-23 | done, deployed (`axioma-admin` restarted) | — |
| ax5m-bn instance | 5m bot on Binance BTCUSDT data (QuestDB source; spread guard uses cTrader quotes) + exact order-ownership fix | merged | deployed 2026-11-21 09:13 | signal comparison vs ax5m at 17:15 UTC (scheduled) |
| Transient broker errors | Retry `CANT_ROUTE_REQUEST`-type auth errors with backoff (honoured on reconnects too); `ALREADY_LOGGED_IN` continues; handshake timeouts transient; give-up after 30 min → exit 4 (restarted) | merged (two fixes) | deployed 2026-11-21 09:13 on all six bots | watch `broker_transient` |
| Fabric research dump (P1) | All research data → Fabric SQL DB `axioma-research` (schemas market, trading, bars, archive, meta), verified per day; every table PK rowstore (3 heaps) and mirrored to OneLake (is_replicated = 1 on all 36) | `tools/fabric_sink/` (merged) | **done** to 2026-11-21 13:00 UTC: 34 tables, ≈ 405 M rows, ≈ 16 GB; incremental: `nice -n 10 venv/bin/python -m tools.fabric_sink load --workers 2` then `verify` (manual until P4) | a slice whose QuestDB count shrank (TTL) is never reloaded, so Fabric keeps evicted rows |
| Platform P0 verify | Unknowns U1–U6 | merged (`docs/DATA_PLATFORM.md` §9) | done: CCI tables don't mirror → all Fabric tables PK rowstore (D3); capacity is a **trial** (FTL64); QuestDB TTL semantics verified (evicts on commit only → backstop job needed) | owner UI checks (§8) |
| Platform P2 bus | NATS JetStream container + `dataplane/` (envelope v1, streams, publisher/consumer, row builders) | merged | **gate passed**: 1.2 M msgs at 10 k/s, 0 loss; kill tests 0 loss | — |
| Platform P3 Binance via bus | Collectors publish to the bus only; `dataplane-qdb-writer` writes `bn_*` | merged, **cut over 2026-11-21 18:13** | gate passed 17:52–18:11 (counts and keys equal on 6 tables, p99 320 ms, 0 gaps; restart tests 13:48 equal); shadow `bn_*_v2` tables unused, to be dropped in P9 | — |
| Platform P4 Fabric shipper | `dataplane-fabric-shipper` | merged, running | backlog shipped; legacy depth/L2 replay (`dataplane.tools.replay_legacy`) running for 08:00–13:15 | gate: `python -m dataplane.check_p4 --hours 72` (3 days of equal hourly counts) + 2 h forced-stop catch-up |
| Platform P5 cTrader via bus | collector `BusSink`, qdb-writer → `ct_depth`/`ct_spot` (HOUR TTL 47), shipper → `market.ct_depth` | merged, **cut over 2026-11-23** (owner decision): the bus is the only cTrader path; collected account 48449283 only; the 48664595 collectors (`SINK=both`) stopped; es-forwarder never installed and retired | every `agg_dom` stream-day 2026-11-05 → 11-22 equal in `market.ct_depth` (`ct_depth_history --verify-only`, 0 gaps); the P5 gate is moot (`check_p5` kept as a tool, no role) | verify the cutover day once the 48664595 collectors are stopped |
| Platform P7a/b trading + backfill | trade_warehouse dual-writes Fabric `trading.*`; backfill writes Fabric `market.ct_tick` | merged, live | gates passed: scorecard W47 identical from both sources; 7-day backfill re-run 1,726,390 fetched / 0 inserted | — |
| Platform P7c research loaders | `research/common/fabric.py`; leadlag, binance_wide, binance1m read Fabric for data > 20 h old (`AXIOMA_RESEARCH_SOURCE`, `--live-source`) | merged | gate: 49/49 loader windows identical; D10 frozen extract | **follow-up (before Eventhouse deletion):** `leadlag/kusto.py` still falls back to Kusto for days not in `archive.kusto_agg_dom_*`; `binance1m/cfd.py`, `strategy_factory/sources.py` are pinned to 48664595 (no new rows): repoint to `market.ct_depth` 48449283 |
| Platform P7d bars + webapp | export_flat dual sink SQLite + Fabric `bars.*`; QuestDB/Fabric depth sources | merged; **switched 2026-11-23**: `EXPORT_FLAT_SOURCE=questdb`, `WEBAPP_RAW_SOURCE=platform` (no Kusto) | QuestDB-built bars equal the Kusto-built SQLite rows (3 880 cells, 0 differ) | optional backfill of the 48449283 bars 2026-11-22 05:20 → cutover from Fabric (`docs/flat-export.md`) |
| Platform P6 bots on QuestDB | `qdb_source.py`, `[data] source = questdb`, `[signal]` per symbol | merged; ax1m, ax5m, ax15m, ax30m, ax1h on `source = "questdb"` with `[signal]` 48449283/41 and /114 since the cutover restart (2026-11-23) | parity gate moot (no KQL copy of 48449283); QuestDB path primary since 2026-11-22 02:12 | watch `data_source` / `qdb_stale` / `qdb_gap` risk events for a week |
| Platform P10 Eventhouse | owner 2026-11-23: retire; Event Hub ingestion stops with the 48664595 collectors | **decided: retire**; nothing on the live path reads Kusto | all `agg_dom` history in `market.ct_depth` (verified) | owner: final OK to delete the Eventstream / Eventhouse items, after the research/tool follow-ups (P7c row, DATA_PLATFORM.md §13) |
| Platform P8 status | data-platform sections in `webapp/status.py` (`RETENTION_ENFORCED = True`) | merged, live | — | — |
| Platform P9 QuestDB hot store | **48 h** (owner 2026-11-21, supersedes 24 h): every hot table HOUR TTL 47 WAL, source of truth `dataplane/p9.py` `QDB_RETENTION_HOURS`; `dataplane-qdb-retention.timer` keeps 47 h and drops only hours Fabric holds; `ct_tick`/`ct_backfill_log` Fabric only | done; 48 h live since 2026-11-21 23:55 (fills back to 48 h by ≈ 11-23) | `*_old` rollback copies dropped 2026-11-22 21:3x UTC (17 tables, each Fabric-covered; `check_p9` PASS) | bots fine for a week (to 2026-11-28) |
| Data platform redesign | QuestDB = hot store (24 h max); Fabric = permanent research platform; streams written once, fanned out event-driven | merged (`docs/DATA_PLATFORM.md`) | designed: local NATS JetStream as the single write → QuestDB (24 h), Fabric SQL (60 s batches), existing Eventstream; phases P0–P10 | D1–D10 approved 2026-11-21; P0 verify + P2 bus running |

## 7. Branches and merge order

`main` = what is deployed. Pending: `feat/collector-controls` (collector Stop/Start/Remove/Add for both venues on `/admin/collectors`, new `binance-collector-ctl` helper, running-bot signal guard; after merge the owner installs the helper per `deploy/admin-app/INSTALL.md` "Binance collector control" and restarts `axioma-admin`). `feat/ctid-login` (unified cTrader ID login, collector-ctl helper; integrates `feat/ctid-client`, `feat/ctid-store`, `feat/collector-ctl`, `fix/collector-ctl-review`, `feat/ctid-admin-ui`; awaits the owner's OK to merge, then the owner installs the helper per `deploy/admin-app/INSTALL.md` "Collector control" and restarts `axioma-admin`). `chore/token-store-only` (all bots and the tick backfill take their token pair from the account store; then the static token copies can be deleted, see CHANGELOG 2026-11-23). Merged 2026-11-23: `fix/collector-token-store` (collectors read the account token store, deployed 05:48 UTC; refresh threshold 72 h), `feat/all-strategies-deployable`, `feat/ct-source-48449283` (cTrader source = 48449283 via QuestDB for bots, export_flat, webapp and status; es_forwarder consumer deleted; history verify tool) and `chore/check-p5-skip-no-reference` (check_p5 lists bus-only streams as "no reference"; kept as a tool, the P5 gate itself is moot after the cutover). Next: the P7c research follow-ups, then the owner's OK for P10 deletion. (Two `worktree-bridge-cse_*` worktrees predate this work.)

## 8. Open decisions

| Decision | Options | Decided by | When |
|---|---|---|---|
| Run collectors as a non-root user | collectors run as root and read token files in a directory the `axioma` user controls (pre-existing; found in the collector-ctl review) | owner / architect | any time |
| **Delete the Eventhouse / Eventstream (P10)** | `agg_dom` history is fully in `market.ct_depth` (verified); first repoint the remaining Kusto readers (research leadlag/binance1m/strategy_factory, trade_warehouse `--quotes kusto`, build_vap, kql-check/qdb-check `--against-kql`, check_p5), then delete in the Fabric UI | owner | after the follow-ups |
| **Execution-quote reference for the scorecard** | `tools.trade_warehouse` `--quotes kusto` (default of `scorecard`) reads `agg_dom` of the execution account 48664595, which has no rows after the cutover (delay legs fall back to journal bars). Options: a `market.ct_depth` quote source keyed to 48449283 (same prices, mean diff 0.00 bp) or `--quotes none` | owner / implementer | before the next Monday scorecard (2026-11-30) |
| **Production migration** | plan in `docs/MIGRATION_PLAN.md`; needs M1 to M6 (target, region, demo or live, secrets, access, order vs Eventhouse retirement) | owner | before phase 0 |
| **Fabric capacity is a trial** (`FTL64`, Southeast Asia) | buy an F SKU and move workspace `prod_axioma` to it before the trial ends (likely ~2027-01-16; check Fabric → Account manager); check CU headroom in the Capacity Metrics app | owner | before 2027-01-08 |
| Eventstream UI checks | in `dom_stream` → Add destination: is "SQL database" offered? Is the Activator `My activator` (receives every event) used by any rule — if not, remove it to save CU | owner | any time |
| Embeddings API for `research/embeddings` | set a working `EMBEDDINGS_BASE_URL` / `EMBEDDINGS_API_KEY` in `.env` (the old Azure endpoint no longer exists) | owner | when embeddings research resumes |
| Keep or drop each bot timeframe | CONTINUE / DROP / NEED MORE DATA per the execution playbook's rule | weekly scorecard | first verdict once each instance has its minimum sample |
| First execution experiment | `stop_k` 4 → 3 on ax1m: phase 1 free replay on the next ~175 trades; phase 2 twin instance `ax1m-s3` only if phase 1 passes (playbook §A) | playbook rule | ready to start (replay phase needs no deploy) |
| Wire any Binance factor into a bot | no entry signal; candidates for sizing / stops / spread guard: Binance activity → next-minute CFD vol and quote rate (H46/H48, B8), OI change → vol (H30); filter B9a/H54 weak | sealed confirmation | 2027-01-08 |
| Correct ax1m trade 58 | needs broker deal history for position 699530769 | owner | open |
| Fix the one-bar rollover backstop | `execution.py` HOLD branch re-arms the exit backstop with a ms value where seconds are expected (backstop ~1000x late after a rollover on all running bots); a one-line fix changes running-bot behaviour only in the failure path | owner | with the next bot restart |
| QuestDB retention | **decided:** 24 h maximum (hourly partitions + TTL), after Fabric copy + fan-out are live | owner (2026-11-21) | per the phase plan |
| Local receive time in cTrader collector | add `recv_ts` (changes `agg_dom` contract) | owner | open |

## 9. Key findings in force

- Binance XAUUSDT and the XAUUSD CFD carry one price; sub-second offsets are at the broker-clock noise floor. No Binance factor makes the 1m bot's entry profitable.
- Binance activity (volume, trade count, |OI change|) predicts the next minute's CFD quote rate and realised vol (validation t 7–30, also on acgmarkets); no direction effect survives the ~0.2 bp icmarketssc round trip; the CFD reopens at the perp price after closures (weekend beta 0.95) with no tradeable drift after.
- The 1m bot's base signal loses ≈ −0.8 to −1.05 bp per trade after costs in simulation.
- Screens on 15m/30m agree in sign with 5m/1m (reversal / POC reversion) but no edge survives costs; 1h has too few blocks.
- Execution (first live day): controllable costs ≈ −1.4 bp/trade (ax1m: entry delay −0.42, spread −0.50, slippage −0.23, commission −0.44) against a per-trade sd of 25–50 bp; outcome is driven by the edge and stop-outs. Levers are worth ≤ ~1 bp each and need paired tests. Maker entry/exit lose to adverse selection in replay.
- Only icmarketssc account 48449283 is collected live (acgmarkets retired 2026-11-21, 48664595 on 2026-11-23); their `agg_dom` history is in Fabric `market.ct_depth`, `ct_tick` history in `market.ct_tick`.
- The collected feed is account 48449283 (live host) since 2026-11-23; the bots trade DEMO 48664595. Both carry the same quotes: 10 s bucket mids differ by mean +0.002 bp (XAUUSD) / +0.006 bp (BTCUSD), sd 0.28 / 0.57 bp, identical median spreads (0.252 / 0.824 bp); the demo feed is a throttled copy with about half the depth events (one per ~0.37 s vs ~0.17 s).
- The bot's Binance 1m bars (10 s mids) reproduce the factory's archive-kline reversal_1m almost exactly (z corr ≥ 0.9998) but not range_reversal_60m (z corr 0.84 XAUUSDT, 0.98–0.99 BTC/ETH: bucket mids span ~70 % of the trade high-low); XAUUSDT-rng60-rev1 entries agree on 2 of 3 bars (`docs/STRATEGY_ARTIFACTS.md`).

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
| Binance collector | `binance_collector/README.md`, `binance_collector/SCHEMA.md` |
| Lead-lag / Binance factors | `research/leadlag/INTERPRETATION.md`, `research/binance1m/FINDINGS.md`, `research/binance_wide/FINDINGS.md`, `research/binance_wide/PREREGISTRATION.md` |
| Historical cTrader ticks | `tools/ctrader_backfill/README.md` |
| Data platform design and migration plan | `docs/DATA_PLATFORM.md` |
| Add/remove collector symbols, stop a bot, change a bot's symbol | `docs/OPERATIONS.md` |
| Working rules | `CLAUDE.md` |
