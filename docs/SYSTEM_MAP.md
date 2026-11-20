# System map

**What runs, where it lives, what depends on what — current state only.** History is in
[CHANGELOG.md](CHANGELOG.md). This file is rewritten (not appended) whenever something changes.

Last updated: 2026-11-20 22:45 UTC

---

## 1. At a glance

```mermaid
flowchart LR
  subgraph Brokers["cTrader (live feed)"]
    ICM[icmarketssc 48664595<br/>XAUUSD 41, BTCUSD 10026]
    ACG[acgmarkets 49208255<br/>XAUUSD 136]
  end
  subgraph Binance["Binance USDⓈ-M futures"]
    BN[XAUUSDT · XAGUSDT<br/>PAXGUSDT · XAUTUSDT]
  end
  DEMO[cTrader DEMO account<br/>icmarketssc, hedged]

  ICM & ACG -->|ctrader-collector@| EH[Azure Event Hub] --> KQL[(Kusto dom_ctrader<br/>agg_dom)]
  BN -->|binance-collector@| QDB[(QuestDB local<br/>bn_* tables)]
  KQL -->|export_flat cron| SQL[(SQLite axioma.db<br/>metrics_1m…1h)]
  KQL -->|10 s buckets| BOT[autotrade instances<br/>ax5m · ax1m]
  BOT -->|orders| DEMO
  BOT --> JRN[(journals<br/>state/*/autotrade.db)]
  JRN -->|trades-report cron| REP[reports/*.json] --> WEB[webapp /analytics /status]
  SQL --> RES[research/]
  QDB --> RES
  KQL --> RES
```

## 2. Running services

| Service | What it does | Code | Writes to | Status |
|---|---|---|---|---|
| `ctrader-collector@icmarketssc-48664595-XAUUSD` | Live XAUUSD depth → Event Hub | `/root/data-mining-project/collector/` | Kusto `agg_dom` (icmarketssc/41) | running |
| `ctrader-collector@icmarketssc-48664595-BTCUSD` | Live BTCUSD depth | same | `agg_dom` (icmarketssc/10026) | running |
| `ctrader-collector@acgmarkets-49208255-XAUUSD` | Live XAUUSD depth, 2nd broker | same | `agg_dom` (acgmarkets/136) | running |
| `binance-collector@{XAUUSDT,XAGUSDT,PAXGUSDT,XAUTUSDT}` | L2 book, top of book, trades, mark/index/funding | `binance_collector/` | QuestDB `bn_*` | running (code uncommitted on main, see §7) |
| `questdb` (docker) | Local time-series DB, 127.0.0.1:9000/8812/9009 | image `questdb/questdb:10.1.0` | `/var/lib/questdb` | running |
| `ctrader-autotrade` (ax5m) | 5-min bot, DEMO | `ctrader_autotrade/`, `config.toml` | `state/autotrade.db` | running |
| `ctrader-autotrade-1m` (ax1m) | 1-min bot, DEMO | `config.1m.toml` | `state/ax1m/autotrade.db` | running |
| `axioma` | Flask webapp (terminal, /analytics, /status) | `webapp/` | — | running |
| `nginx` | Reverse proxy | — | — | running |

All services run from the **main checkout** `/root/axioma-analytics` (never from a worktree).

## 3. Scheduled jobs

| Schedule (UTC) | Job | File |
|---|---|---|
| every 1 / 5 / 15 / 30 / 60 min | `export_flat.py --timeframe {1m,5m,15m,30m,1h}` KQL → SQLite | `/etc/cron.d/axioma-flat` = `deploy/axioma-flat.cron` |
| 00:20 daily | `autotrade trades-report --last-day` for ax5m, ax1m | `/etc/cron.d/axioma-trades-report` = `deploy/axioma-trades-report.cron` |

## 4. Data stores

| Store | Location | Holds | Written by | Read by |
|---|---|---|---|---|
| Kusto `dom_ctrader` | Fabric Eventhouse (URI in `.env`) | `agg_dom` (top of book + depth per event), `dom_book_snapshot`, `metrics_5m` | Event Hub → Eventstream | bots, export_flat, research, webapp |
| SQLite `axioma.db` | `webapp/data/axioma.db` | `metrics_1m/5m/15m/30m/1h` bars | export_flat cron | research screens, webapp |
| QuestDB | `/var/lib/questdb` | `bn_book_ticker`, `bn_agg_trade`, `bn_depth_update`, `bn_depth_snapshot`, `bn_book_l2`, `bn_mark_price`, `bn_collector_event` (schema: `binance_collector/SCHEMA.md`); `ct_tick`, `ct_backfill_log` (being filled, §6) | binance collectors, tick backfill | research |
| Autotrade journals | `ctrader_autotrade/state/<instance>/autotrade.db` | runs, signals, orders, fills, trades, risk events, transitions | each bot | trades-report, analysis |
| Research cache | `research/leadlag/cache` (gitignored) | Binance archive downloads, Kusto pulls | research | research |

Disk: QuestDB grows ≈ 6–7 GB/day for XAUUSDT plus the three newer symbols; no retention policy yet (§8).

## 5. Autotrade instances

All: DEMO account (icmarketssc, hedged), symbols XAUUSD + BTCUSD, `entry_z` 1.0, taker entry and exit, `stop_k` 4.0, `grace_s` 2, time exit after one bar. Signal = z-score of `poc_reversion_<POC window>`.

| Instance | Timeframe | Signal | Risk limits (daily loss / trades per day) | State |
|---|---|---|---|---|
| ax5m | 5m | `poc_reversion_4h` | 150 bp / 200 | running |
| ax1m | 1m | `poc_reversion_1h` | 1000 bp / 1000 | running |
| ax15m | 15m | `poc_reversion_4h` | tbd | **planned** — code in progress (§6) |
| ax30m | 30m | `poc_reversion_4h` | tbd | **planned** |
| ax1h | 1h | `poc_reversion_4h` | tbd | **planned** |

## 6. Workstreams

| Workstream | Question / goal | Branch (worktree) | Status | Next step |
|---|---|---|---|---|
| Binance collector | Keep live Binance L2 + trades | `feat/binance-collector` | done, deployed from uncommitted copy | merge |
| Research timeframes | 15m/30m/1h screens (4 h feature windows) | `feat/research-timeframes` | done; no tradeable edge, 1h too thin | merge |
| Lead-lag study | Does Binance lead the CFD? | `research/leadlag-orderflow` | done: **no tradeable lead** | rerun on live icmarketssc ~2026-12-04 |
| 1m Binance factors | Binance factors for the 1m bot | `research/binance-1m-factors` | done: **no factor helps entry**; B8 (activity→vol) confirmed | live rerun ~2026-12-12 |
| Wide Binance hypotheses | ≥40 hypotheses, 10 families | `research/binance-wide-hypotheses` | **running** | confirmation on data from 2026-11-21 |
| cTrader tick backfill | XAUUSD ticks back to 2025-12-11 → `ct_tick` | `feat/ctrader-tick-backfill` | **running** | feeds wide hypotheses |
| Bot timeframes | ax15m / ax30m / ax1h demo instances | `feat/autotrade-timeframes` | **running** | merge + deploy before Sunday open |
| Execution journal | Broker timestamps, quotes at send/fill, latency, reject codes | `feat/autotrade-exec-journal` | **running** | merge + restart bots |
| Execution analysis | Trade warehouse, cost decomposition, playbook, timeframe verdicts | `research/execution-analysis` | **running** | weekly scorecard |
| Docs | This map + changelog | `chore/docs-system-map` | in review | merge |

## 7. Branches and merge order

Nothing below is merged into `main` yet. `main`'s working copy holds **uncommitted duplicates** of the
collector, research-timeframes and lead-lag requirements changes because production runs them; they
disappear when the branches are merged.

```mermaid
flowchart LR
  WR[chore/worktree-rule] --> DOC[chore/docs-system-map]
  RT[feat/research-timeframes] --> AT[feat/autotrade-timeframes]
  LL[research/leadlag-orderflow] --> B1[research/binance-1m-factors] --> BW[research/binance-wide-hypotheses]
  BC[feat/binance-collector]
  TB[feat/ctrader-tick-backfill]
  EJ[feat/autotrade-exec-journal] -.optional.-> EA[research/execution-analysis]
```

Merge order: `chore/docs-system-map` (includes worktree rule) → `feat/binance-collector` →
`feat/research-timeframes` → `feat/autotrade-timeframes` → `feat/autotrade-exec-journal` →
`research/leadlag-orderflow` → `research/binance-1m-factors` → the rest as they finish.
Independent branches can merge in any order.

## 8. Open decisions

| Decision | Options | Decided by | When |
|---|---|---|---|
| Merge pending branches into `main` | merge in the order of §7 | owner | now (needed before deploying new bots) |
| Keep or drop each bot timeframe | CONTINUE / DROP / NEED MORE DATA per the execution playbook's rule | weekly scorecard | first verdict once each instance has its minimum sample |
| Wire any Binance factor into a bot | none today; candidates B8 (sizing), B9a (filter) | live reruns | ~2026-12-12 |
| QuestDB retention | e.g. keep `bn_depth_update` N days, others longer | owner | within ~3 weeks |
| Local receive time in cTrader collector | add `recv_ts` (changes `agg_dom` contract) | owner | open |

## 9. Key findings in force

- Binance XAUUSDT and the XAUUSD CFD carry one price; sub-second offsets are at the broker-clock noise floor. No Binance factor makes the 1m bot's entry profitable.
- The 1m bot's base signal loses ≈ −0.8 to −1.05 bp per trade after costs in simulation.
- Screens on 15m/30m agree in sign with 5m/1m (reversal / POC reversion) but no edge survives costs; 1h has too few blocks.

## 10. Where to look

| Topic | Doc |
|---|---|
| Autotrader design / operations | `ctrader_autotrade/DESIGN.md`, `ctrader_autotrade/README.md` |
| Flat export | `docs/flat-export.md` |
| Status page | `docs/system-status.md` |
| Research pipeline | `research/README.md` |
| Binance collector | `binance_collector/README.md`, `binance_collector/SCHEMA.md` |
| Lead-lag / Binance factors | `research/leadlag/INTERPRETATION.md`, `research/binance1m/FINDINGS.md` |
| Working rules | `CLAUDE.md` |
