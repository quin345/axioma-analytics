# System map

**What runs, where it lives, what depends on what — current state only.** History is in
[CHANGELOG.md](CHANGELOG.md). This file is rewritten (not appended) whenever something changes.

Last updated: 2026-12-17 (the Vultr VM is gone; §1 to §5 rewritten, former setup in `REBUILD_REFERENCE.md`. Also branch `chore/archive-negative-research`: studies without a positive outcome moved to `research/archive/`; the Dual Investment positions page left the admin app; §2, §6, §10). Before: 2026-12-15 (branch `docs/tick-data-model`: tick data analytics model in `docs/data-model/tick-analytics/`; §6, §7, §10). Before: 2026-12-14 (branch `docs/data-model`: data model documentation set in `docs/data-model/`; §10). Before: 2026-12-12 (branch `feat/vercel-deploy`: the public site made deployable on Vercel, not merged, not deployed; §6, §7, §8). Before that: 2026-12-02 (branch `feat/dual-positions-filter`: Dual Investment positions page filters; §2). Before that: 2026-12-01 (branch `feat/dual-investment-positions`: Dual Investment positions dashboard in admin, merged to `main` as `1b7e4e6`, not deployed; §2). Before that: 2026-12-01 (branch `feat/dual-investment-dedupe-strike`: Dual Investment page option to keep one listing per strike, not merged; §2). Before: 2026-11-28 (branch `feat/bn-extra-streams`: Binance liquidations, trading session, optional 20-level book; not deployed; §4, §6, §7, §8). Before: 2026-11-26 20:50 UTC (gate follow-up: P4 catch-up PASS; qdb-check reads the signal account 48449283; XAUUSD feed silent since 19:30 UTC, collector restarted; the rest as of 2026-11-25 03:35 UTC) (§6, §7, §9: grid + martingale research, gm-v1 merged as `3c8961e`, $500 kill switch variant on branch `research/grid-killswitch`; the rest as of 2026-11-24 23:03 UTC)

Basis: the owner reported the VM removed on 2026-12-17. Fabric has not been checked since. "Deployed" and "running" in §6 to §9 describe the former host.

---

## 1. At a glance

**Nothing is running.** The Vultr VM was removed and is treated as a total loss. No ticks are collected, no bot trades, and
no job writes to Fabric.

| Part | State |
|---|---|
| Code | Safe in this repository |
| Fabric SQL `axioma-research` | The only copy of the tick history. Not checked since the removal. The capacity is a trial, likely ending about 2027-01-16 |
| Collectors, NATS, QuestDB, writers, shipper | Gone |
| Bots | Gone. The demo account 48664595 may still hold positions they opened |
| Admin app, webapp | Gone with the VM; the public site needs the Vercel deployment (`README.md`, "Deploying to Vercel") |

## 2. Running services

None. The former units, with code and settings, are in [REBUILD_REFERENCE.md](REBUILD_REFERENCE.md) §2.

## 3. Scheduled jobs

None. The former schedule is in [REBUILD_REFERENCE.md](REBUILD_REFERENCE.md) §3.

## 4. Data stores

| Store | State |
|---|---|
| Fabric SQL `axioma-research` (`market`, `bars`, `trading`, `archive`, `meta`) | Expected intact. It ends at the last batch shipped before the VM stopped |
| Kusto `dom_ctrader` | History up to 2026-11-23, same Fabric trial |
| QuestDB and the NATS bus | Lost. Only events not yet shipped to Fabric are gone for good; the shipper ran every 60 s |
| SQLite `axioma.db` | Lost. The 1-minute to 1-hour bars were also written to Fabric `bars.*`; volume-at-price records were not all copied |
| Autotrade journals | Lost. Trades were synced to Fabric `trading.*` every 5 minutes |
| Research outputs, caches and the frozen extract (`research/binance_wide/frozen/`) | Lost. Public Binance archives can be downloaded again |
| `.env`, token files, `/etc` settings, bot configs | Lost. New credentials are needed on any new host |

## 5. Autotrade instances

None. The seven former demo bots are listed in [REBUILD_REFERENCE.md](REBUILD_REFERENCE.md) §5. Four of them ran strategies
that are now archived for having no edge.

## 6. Workstreams

All rows below are merged into `main` unless stated. "Deployed" means the code ran on the former host.

| Workstream | Question / goal | Status | Next step |
|---|---|---|---|
| Binance collector | Keep live Binance L2 + trades | done; Rust `bn-collector` running | — |
| Research timeframes | 15m/30m/1h screens | done; no tradeable edge, 1h too thin | — |
| Lead-lag study | Does Binance lead the CFD? | done: **no tradeable lead**; archived | — |
| 1m Binance factors | Binance factors for the 1m bot | done: no factor helps entry; B8 (activity→vol) confirmed | live rerun ~2026-12-12 |
| Binance 5-minute screen | 21 pre-registered hypotheses on 5 min bars (`research/archive/binance5m/`) | **Run 2026-12-11: powered; verdicts NOT VALID.** The block-IC statistic (`pipeline/screen.py`) fails a random-walk null: `range_reversal_1h` and `reversal_5m` keep their IC (0.25, 0.10) on random prices, and pooled holdout IC is about zero for the three "confirmed" hypotheses. No hypothesis is supported. Findings: `research/archive/binance5m/FINDINGS.md`. Any new screen needs a new pre-registration and a null gate | none; revisit only with a new pre-registered design |
| Wide Binance hypotheses | 59 pre-registered hypotheses (`research/binance_wide/`) | done: Binance predicts next-minute CFD activity and volatility, not direction | the sealed confirmation cannot run as registered (§8) |
| 1m strategy factory | Per symbol (XAUUSDT, BTCUSDT, ETHUSDT): 20 pre-registered hypotheses → top 3 → strategy artifacts (`research/strategy_factory/`) | one real run per symbol, all with research verdict NOT DEPLOYABLE (net after costs XAUUSDT-rng60-rev1 -1.16 bp CFD, BTCUSDT-rev1-rng60 -0.33 bp CFD, ETHUSDT-rev1-rng60 -8.11 bp Binance) | collector-L2 and BTCUSD-CFD hypotheses refused until 70 valid days (about 2027-01-30); forward window (2026-11-20 on) sealed |
| 2R take-profit study | Does a take-profit at 2 x the stop help the bot templates? (`research/archive/tp_study.py`, `research/output/tp2r_backtest.md`) | done, merged (`1430876`): lowers net per trade on BTCUSD / XAUUSD / ETHUSD templates | — |
| Grid + martingale, no stop (research only) | Aggressive two-sided grid with martingale sizing and no stop loss on XAUUSD, BTCUSD, ETHUSD (`research/archive/grid_martingale/`, pre-registration gm-v1; cards `research/archive/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-martingale/`, card.md + results.json only, no strategy.toml, so not in the deploy catalog) | done, merged into `main` (`3c8961e`): no claimable edge on any symbol; headline held-out BTCUSD and ETHUSD accounts ruined, XAUUSD +6.4 % (max DD 3.8 %) with 20 % bootstrap 90-day ruin | RESEARCH ONLY, demo-only at most, never live |
| Grid + martingale with a $500 kill switch (research only) | Same grid, account kill switch at equity <= 9,500 USD (flatten, cancel, stop); spacing / factor re-picked on in-sample (`research/archive/grid_martingale/killswitch.py`, PREREGISTRATION.md addendum A; cards `research/archive/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-killswitch500/`, card.md + results.json only, not in the deploy catalog) | done on branch `research/grid-killswitch` (not merged): no claimable edge on any symbol; held-out XAUUSD -0.6 % (switch never fired), BTCUSD -5.5 % and ETHUSD -5.0 % (switch fired 2026-08-19 / 09-11); worst realised loss 934 USD (BTCUSD, closing cost on a 50 bp / x1.6 book) | RESEARCH ONLY, NOT deployed; merge is the owner's call |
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

Merged and no longer needed (still exist as branches or worktrees, listed by `git branch` / `git worktree list`): `feat/autotrade-take-profit`, `fix/ctrader-stream-names`, `feat/ctrader-broker-account-keys`, `fix/rebase-autotrade-start`, `research/grid-martingale`, and the `worktree-agent-*` branches that point into `main`. Two `worktree-bridge-cse_*` worktrees (`91079eb`) predate this work. Next merge order: none pending besides the rows above.

## 8. Open decisions

| Decision | Options | Decided by | When |
|---|---|---|---|
| **New collection host** | a small VM or the owner's own machine; start from `REBUILD_REFERENCE.md`. Until then no new ticks exist | owner | open |
| **Sealed confirmation (2027-01-08)** | its window runs to 2027-01-07, but its CFD source stopped on 2026-11-23 and collection has now ended. Options: withdraw it, or register a new test on data from a new host | owner | open |
| **Delete the Eventhouse / Eventstream (P10)** | `agg_dom` history is fully in `market.ct_depth`; first repoint the remaining Kusto readers (§4: scorecard quotes, research leadlag/binance1m/strategy_factory, build_vap, check tools), then delete in the Fabric UI | owner | after the follow-ups |
| **Scorecard quote reference** | `scorecard` defaults to `--quotes kusto`, reading `agg_dom` of the execution account 48664595 (no rows since the cutover). Options: a `market.ct_depth` quote source keyed to 48449283, or `--quotes none` in the Monday cron line | owner / implementer | before the next Monday scorecard (2026-11-30) |
| **Fabric tables for the new Binance types** | `market.bn_force_order` / `market.bn_trading_session` / `market.bn_book_l20` are not created; until they are, the shipper skips (and acks) those messages, so liquidations live only in QuestDB (TTL 47 h) and the MD_BINANCE stream (72 h, less at its cap). The retention backstop and the P9 coverage check name `market.*` for them and report failures while the Fabric tables are missing (temporary override: `QDB_RETENTION_COVERAGE=bn_force_order=none,...`) | owner / architect | within 47 h of the deploy, or accept losing older liquidations |
| **Data behind the terminal on Vercel** | With the VM off, nothing collects new data. Options: (a) `MAINTENANCE_MODE=1` (holding page, free); (b) Fabric history only (needs the Fabric capacity, a trial, see below); (c) keep a small host for QuestDB + collectors and set `QUESTDB_URL` | owner | before switching DNS to Vercel |
| **Fabric capacity is a trial** | buy an F SKU and move workspace `prod_axioma` before the trial ends (likely ~2027-01-16, see Unverified) | owner | before 2027-01-08 |
| Eventstream UI checks | in `dom_stream` → Add destination: is "SQL database" offered? Is the Activator `My activator` used by any rule — if not, remove it | owner | any time |
| Embeddings API for `research/embeddings` | set a working `EMBEDDINGS_BASE_URL` / `EMBEDDINGS_API_KEY` in `.env` | owner | when embeddings research resumes |
| Wire any Binance factor into a bot | candidates for sizing / stops / spread guard only (activity → vol, OI change → vol) | sealed confirmation | 2027-01-08 |
| Correct ax1m trade 58 | needs broker deal history for position 699530769 | owner | open |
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
- A two-sided grid with martingale sizing and no stop loss (1 % base, 10,000 USD account, Binance perp costs and funding) is ruined by one-way moves of roughly 10-15 % without a retracement: on the held-out window 2026-08-02 .. 11-19 the in-sample-chosen BTCUSD (100 bp, x2) and ETHUSD (100 bp, x1.6) accounts were liquidated (2026-08-21, 2026-11-08), 60 % / 15 % of daily BTCUSD / ETHUSD starts were ruined within 30 days; XAUUSD survived (+6.4 %, max DD 3.8 %) but 20 % of its bootstrap 90-day paths were ruined. Most in-sample cells were ruined too (9-10 of 15). `research/archive/strategy_catalog/*-grid-martingale/card.md`.
- A $500 account kill switch on the same grid (stop at equity <= 9,500 USD, re-picked on in-sample) bounds the loss but does not make it profitable: held-out XAUUSD 400 bp / x1.3 -0.6 % (never fired), BTCUSD 50 bp / x1.6 -5.5 % (fired day 17.6, realised 550 USD), ETHUSD 400 bp / x1.3 -5.0 % (fired day 40.6, realised 503 USD); 100 % of held-out BTCUSD and ETHUSD 90-day rolling starts hit the switch. On Binance perp 1m bars the overshoot beyond 500 USD comes almost entirely from the cost of closing the gross position (up to 434 USD on a 535,000 USD BTCUSD book), not from price gaps (largest at-fire excess 30 USD, from fill costs); checking only once a minute raised one in-sample BTCUSD loss to 2,029 USD. `research/archive/strategy_catalog/*-grid-killswitch500/card.md`.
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
| Archived studies and their verdicts | `research/archive/README.md` |
| Lead-lag / Binance factors | `research/archive/leadlag/INTERPRETATION.md`, `research/binance1m/FINDINGS.md`, `research/binance_wide/FINDINGS.md`, `research/binance_wide/PREREGISTRATION.md` |
| Historical cTrader ticks | `tools/ctrader_backfill/README.md` |
| Data platform design and migration plan | `docs/DATA_PLATFORM.md`, `docs/MIGRATION_PLAN.md` |
| Data model (conceptual, logical, physical; generated table catalog) | `docs/data-model/README.md`, `tools/datamodel/gen_physical.py` |
| Tick data analytics model (requirements to flows and quality) | `docs/data-model/tick-analytics/README.md` |
| Add/remove collector symbols, stop a bot, change a bot's symbol | `docs/OPERATIONS.md` |
| Working rules | `CLAUDE.md` |
