# Strategy factory (1-minute, one symbol per run)

Turns the collected and archived data of one Binance USD-M symbol into a named, catalogued trading strategy:
20 pre-registered hypotheses -> screen -> top 3 -> strategy (direction / confirm or filter / size) -> backtest on
both execution paths -> card in research/strategy_catalog/SYMBOL-strat-name/. The timeframe is fixed at 1 minute.

* Pre-registration: PREREGISTRATION.md (prose) and registry.py (authority), pinned by prereg.lock
  (sf1m-v1.1). A real run refuses to start if either file changed.
* Data inventory and history limits: docs/STRATEGY_FACTORY_DATA.md.
* Catalog: research/strategy_catalog/INDEX.md. Also visible read-only in the admin app: /admin/research (list) and
  /admin/research/NAME (card, strategy.toml, a link to deploy it; admin_app/research_pages.py).
* Output of a run: the card AND the strategy artifact strategy.toml (below); the owner deploys it at his own discretion
  on the admin page /admin/catalog, with its own parameters or others (docs/STRATEGY_ARTIFACTS.md).

## Layout

| File | Purpose |
|---|---|
| registry.py | the 20 hypotheses per symbol, tiers, minimum samples, split, statistic, selection, strategy and cost constants |
| prereg.py | generated hypothesis tables of PREREGISTRATION.md, the lock (SHA-256) and its check |
| paths.py | main-checkout caches (read-only), local cache, output and catalog folders |
| sources.py | loaders on one minute grid: archive klines / index / premium / bookDepth / metrics (binance_wide.archive; main-checkout caches first, downloads to research/strategy_factory/cache), CFD ticks (Fabric market.ct_tick, aggregated to 10 s in SQL), CFD depth (ct_depth), collector 10 s quotes and 5-level book (binance5m.bars, QuestDB / Fabric) |
| features.py | the registered features, controls (ctl_*), targets (fwd_ret_h, fwd_vol_h), point in time; segment labels |
| screen.py | minimum-sample refusal, partial block IC with day clusters and HAC t (binance_wide.stats), Simes + BH, validation veto, redundancy, top 3 with roles |
| strategy.py | strategy spec from the top 3 and the role z-signals |
| backtest.py | bot-like simulation (rollover, flip, time exit, stop, size, confirm, filter), Binance taker and cTrader CFD cost paths, metrics with day-block bootstrap, entry_z choice on discovery |
| deploy.py | deployability gap against the live bot |
| tp_study.py | research only: reproduces a recorded run and compares an opt-in take-profit (backtest.simulate tp_r / tp_mode / tp_first) with the registered exits; report research/output/tp2r_backtest.md |
| catalog.py | naming, card.json / card.md / strategy.toml, INDEX.md / index.json, regenerate() |
| run.py, __main__.py | one run; CLI |
| inventory.py | data coverage counts |
| tests/ | 26 tests on synthetic data (no database, no network) |

## Commands

```bash
cd /path/to/checkout          # the main checkout or a worktree; research/ caches of the main checkout are read-only
venv/bin/python -m research.strategy_factory check                         # lock
venv/bin/python -m research.strategy_factory inventory                     # coverage counts
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol BTCUSDT --dry-run   # one day, machinery only
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol XAUUSDT             # real run -> catalog card
venv/bin/python -m unittest discover -s research/strategy_factory/tests -t .
```

Real runs (one worker per symbol, sequentially or at most two at a time; the three catalog strategies came from runs of 2026-11-22):

```bash
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol XAUUSDT --source auto
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol BTCUSDT --source auto
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol ETHUSDT --source auto
```

Expected cost per run (estimated from the dry runs; 2025-12-08 .. 2026-11-19 is about 497,000 bars):

| Symbol | First-run downloads / reads | Compute | Peak memory |
|---|---|---|---|
| XAUUSDT | none from the archive (all cached); about 345 Fabric ct_tick day queries (a few s each, cached afterwards in research/strategy_factory/cache/fabric) | 10-25 min (POC loop, 63 screen cells with HAC, 4 + 6 backtests) | about 1-2 GB |
| BTCUSDT | about 350 bookDepth + 350 metrics daily files (about 210 MB) | same | same |
| ETHUSDT | klines / index / premium (about 33 files each, about 70 MB) + bookDepth + metrics (about 210 MB) + BTCUSDT klines (cached) | same | same |

Single-threaded Python, one Fabric connection, QuestDB only for the last 44 h of late tiers. Run under nice -n 10.
Data sources: Fabric `market.ct_tick` / `market.ct_depth` / `market.bn_*` for history, QuestDB for recent data (through
`common/fabric.py`, `--source auto|questdb|fabric`), the Binance archives for the long tiers. No Kusto reader is used
by this package (`grep -in kusto research/strategy_factory/*.py` finds none).
One stale default: `sources.cfd_depth_frame` (`sources.py:283`) defaults to account 48664595, which has had no new rows
since 2026-11-23 (the collected account is 48449283); the BTCUSD/ETHUSD CFD depth tier is therefore limited to that
history. Unverified: whether that tier is meant to be re-pointed; owner decision.

## Protocol in brief

* Split (fixed calendar): discovery 2025-12-11 .. 2026-07-31, embargo 1 day, validation 2026-08-02 .. 09-30,
  embargo, test 2026-10-02 .. 11-19; forward (2026-11-20 on) sealed for the archive / cfd_tick tiers.
* Minimum sample: 40 / 15 / 15 valid days (>= 600 complete bars per UTC day); tiers that start after discovery
  (collector, cfd_depth) need 70 valid days on their own split. Below it: insufficient_sample, never picked.
* Statistic: partial Spearman IC per 1-hour block, day-cluster t, one-sided p; HAC slope t alongside; hypothesis p
  = Simes over h = 1, 5, 15; BH q <= 0.10.
* Top 3: pass discovery (q, positive IC and HAC t) and the validation veto (same sign, p < 0.05); pick 1 = best
  direction survivor, picks 2-3 = next best survivors, non-redundant (abs rho < 0.7). No direction survivor:
  NO EDGE, not deployable.
* Roles: direction (z > entry_z), confirm (sign agreement), filter (spread family, z > 2 blocks), size (half size
  at z > 2), journal (duplicate role). Hold = the direction pick's horizon with rollover; stop 4 x sigma_bar.
  entry_z chosen on discovery only.
* Deploy status is separate: every strategy is DEPLOYABLE (forward test / discretionary), whatever the verdict.
* Research verdict on the test window, primary path (XAUUSDT and BTCUSDT: CFD; ETHUSDT: Binance): DEPLOYABLE (demo forward
  test) if net > 0 with 90 % bootstrap lower bound > 0 and validation net > 0; FORWARD-TEST CANDIDATE if net > 0
  only; else NOT DEPLOYABLE (card.json keeps these grade strings; the artifact, card.md and the admin pages word the
  last one as "no edge after costs" and show it beside the deploy status, never as the deploy status).

## Costs (bp of notional, per round trip unless stated)

| Path | Price | Spread | Fee / commission | Other |
|---|---|---|---|---|
| a Binance USD-M taker | perp 1m close | median collected quoted spread (XAU 0.03, BTC 0.02, ETH 0.06) | 4.5 per side (5.0 sensitivity) | 0.42 delay |
| b CFD XAUUSD (icmarketssc 41) | ct_tick CFD mid | per bar from the CFD quotes | 0.89 | 0.17 slip + 0.42 delay; no entries within 10 bars of a closure |
| b CFD BTCUSD (10026) | perp close (proxy) | 0.84 (1.35 at fills) | 0 | 0.17 + 0.42 |
| b CFD ETHUSD (10029) | perp close (proxy) | 17.6 | 0 | 1.03 + 0.42 |

## Catalog layout and naming

research/strategy_catalog/SYMBOL-strat-name/ holds card.json (run id, data window, pre-registration hash, every
hypothesis with coverage, discovery cells, best cell, q, validation, pass flags; top 3 with roles; strategy
parameters; backtest metrics for both paths and all segments; verdict; deployability), card.md (summary) and
strategy.toml (the strategy artifact: [artifact] name, origin "research", run id, prereg hash, deploy status DEPLOYABLE and purpose, research verdict and reason,
signal feed and suggested traded symbol, bot gaps; then the baked-in [instance] timeframe, [strategy] bot keys, [risk],
[kill], [data] timing; no account, symbols or secrets; format in docs/STRATEGY_ARTIFACTS.md). Every run writes it
(deploy.artifact, from catalog.write_card; none for a card without a direction role). INDEX.md and index.json list
every strategy; the five legacy bots' artifacts (poc_reversion_*, origin "legacy") share the folder without a card.
`python -m research.strategy_factory artifacts` rewrites strategy.toml, card.md, the card's deployability and the index of
every card from its card.json (no research rerun, no result changes). Large
outputs (trades parquet, the full card copy) stay in research/output/strategy_factory/RUN_ID (gitignored).

strat-name = the role slugs in role order direction, confirm, filter, size joined by hyphens (journal omitted),
e.g. XAUUSDT-flow15-idxld-actv; no direction survivor: SYMBOL-noedge-slug-slug (or noedge-none); a name already
used by another run gets -r2, -r3. Deterministic from the top 3; slugs are registered.

## Deployability gap (live bot ctrader_autotrade, 1-minute instances, sources kql / questdb / questdb_binance)

Gaps are information shown with the artifact; they never block a deploy (deploy.py). The bot takes every role (direction,
confirm, filter, size), the z-window, the hold and the Parkinson stop as [strategy] keys (docs/STRATEGY_ARTIFACTS.md "Bot
keys") and computes C01-C04 and C13 from its own 1-minute bars (10 s mid buckets; the research used trade klines, so the
inputs differ a little: reversal_1m matches to z corr 0.9999, range_reversal_60m 0.84-0.99). Per registered feature:

| Key | Feature | Live bot today |
|---|---|---|
| C01-C04 | reversal_1m, momentum_15m, momentum_60m, range_reversal_60m | yes, any role |
| C13 | vol_regime_shift | yes, any role (needs 301 bars of warm-up) |
| C05 | poc_reversion_60m | journal only (needs traded volume; the bot's own poc_reversion_1h is a different feature) |
| C06-C08 | taker flow | journal only (needs bn_agg_trade) |
| C09, C10 | premium / index lead | journal only (needs bn_mark_price) |
| C11, C15 | depth imbalance, thin book | journal only (needs +-1 % depth) |
| C12 | activity_predicts_vol | size deploys as events_z (the quote-update proxy); journal only otherwise |
| C14 | oi_shock_vol | journal only (open interest not collected live) |
| L01, L02 | l5 imbalance, microprice | journal only (needs book quantities) |
| L03 | spread_predicts_vol | journal only (not implemented) |
| X01, X02, E01, E02 | cross-feed features | journal only (needs a second feed per bar) |

A strategy whose direction / confirm / filter role is a journal-only signal cannot be deployed unchanged: the deploy
preview shows the bot's refusal ("cannot drive a role") until the owner overrides that role. A journal-only entry is
logged as null and is the only gap the three catalog strategies have (C11 for XAUUSDT, C05 for BTCUSDT and ETHUSDT).

Remaining bot work: the live inputs above (bn_agg_trade taker flow, bn_mark_price, book quantities, +-1 % depth, open
interest, a second feed join), and parity tests of any new feature against research.

## Risks and open questions

* L2 / collector history is 1-2 days: L01-L03 and BTCUSDT X01 / X02 cannot be scored before about 2027-01-30.
  The archive bookDepth bands are the only long depth history.
* XAUUSDT discovery / validation overlap the binance_wide study (CFD targets): disclosed; the forward window is
  the clean confirmation.
* BTCUSD and ETHUSD CFD paths use the Binance price as proxy (basis and CFD-specific noise ignored); ETHUSD's
  17.6 bp spread makes a 1-minute ETHUSD CFD strategy implausible.
* Archive klines have trade prices only: the Binance target is the last trade, not a mid (one-tick bounce).
* Stops are checked on 1-minute high / low and fill at the stop price (no gap slippage beyond the allowance).
* The block IC is biased for slow features (binance_wide finding); the HAC sign gate mitigates, does not remove.
