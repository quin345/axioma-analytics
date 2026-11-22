# Strategy factory (1-minute, one symbol per run)

Turns the collected and archived data of one Binance USD-M symbol into a named, catalogued trading strategy:
20 pre-registered hypotheses -> screen -> top 3 -> strategy (direction / confirm or filter / size) -> backtest on
both execution paths -> card in research/strategy_catalog/SYMBOL-strat-name/. The timeframe is fixed at 1 minute.

* Pre-registration: PREREGISTRATION.md (prose) and registry.py (authority), pinned by prereg.lock
  (sf1m-v1.1). A real run refuses to start if either file changed.
* Data inventory and history limits: docs/STRATEGY_FACTORY_DATA.md.
* Catalog: research/strategy_catalog/INDEX.md. Also visible read-only in the admin app: /admin/research (list) and
  /admin/research/NAME (card, family_stub.toml); no deploy button (admin_app/research_pages.py).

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
| catalog.py | naming, card.json / card.md / family_stub.toml, INDEX.md / index.json |
| run.py, __main__.py | one run; CLI |
| inventory.py | data coverage counts |
| tests/ | 22 tests on synthetic data (no database, no network) |

## Commands

```bash
cd /path/to/checkout          # the main checkout or a worktree; research/ caches of the main checkout are read-only
venv/bin/python -m research.strategy_factory check                         # lock
venv/bin/python -m research.strategy_factory inventory                     # coverage counts
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol BTCUSDT --dry-run   # one day, machinery only
nice -n 10 venv/bin/python -m research.strategy_factory run --symbol XAUUSDT             # real run -> catalog card
venv/bin/python -m unittest discover -s research/strategy_factory/tests -t .
```

Real runs (next phase, one worker per symbol, sequentially or at most two at a time):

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
* Verdict on the test window, primary path (XAUUSDT and BTCUSDT: CFD; ETHUSDT: Binance): DEPLOYABLE (demo forward
  test) if net > 0 with 90 % bootstrap lower bound > 0 and validation net > 0; FORWARD-TEST CANDIDATE if net > 0
  only; else NOT DEPLOYABLE.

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
family_stub.toml (input for a future deploy/catalog/families file: [family] code left to the owner, [research]
provenance, [[pick]] rows; no [deploy] while bot gaps remain). INDEX.md and index.json list every strategy. Large
outputs (trades parquet, the full card copy) stay in research/output/strategy_factory/RUN_ID (gitignored).

strat-name = the role slugs in role order direction, confirm, filter, size joined by hyphens (journal omitted),
e.g. XAUUSDT-flow15-idxld-actv; no direction survivor: SYMBOL-noedge-slug-slug (or noedge-none); a name already
used by another run gets -r2, -r3. Deterministic from the top 3; slugs are registered.

## Deployability gap (live bot ctrader_autotrade, 1-minute instances, sources kql / questdb / questdb_binance)

The bot computes, per traded symbol and from one feed: 10 s mid OHLC, spread, realised volatility, quote-update
count, a quote-update-weighted VAP. Roles are hard-wired (direction = poc_reversion z, confirm = range_reversal_12m
z, size = events_z) and it holds one bar with rollover. Per registered feature:

| Key | Feature | Symbols | Live bot today |
|---|---|---|---|
| C01 | reversal_1m | all (archive) | yes (mid returns from 10 s buckets) |
| C02 | momentum_15m | all (archive) | yes |
| C03 | momentum_60m | all (archive) | yes |
| C04 | range_reversal_60m | all (archive) | yes (range_reversal_12m exists; a 60-bar window needs a parameter) |
| C05 | poc_reversion_60m | all (archive) | partly: the bot builds the POC from quote-update-weighted 10 s mids, not traded volume |
| C06 | taker_flow_1m | all (archive) | no: needs bn_agg_trade in the bot |
| C07 | taker_flow_15m | all (archive) | no: needs bn_agg_trade in the bot |
| C08 | unabsorbed_flow_15m | all (archive) | no: needs bn_agg_trade |
| C09 | premium_reversion | all (archive) | no: needs bn_mark_price (index / premium) in the bot |
| C10 | index_lead_1m | all (archive) | no: needs bn_mark_price index_px in the bot |
| C11 | depth_imbalance_1pct | all (archive_depth) | no: bot has no depth beyond L1 on Binance (bn_book_l5 is 5 levels, not +-1 %) |
| C12 | activity_predicts_vol | all (archive) | partly: the bot's events_z counts quote updates, not trades (proxy available now) |
| C13 | vol_regime_shift | all (archive) | yes (realised_vol_pct per bar) |
| C14 | oi_shock_vol | all (archive_metrics) | no: open interest is not collected live (REST poll needed) |
| C15 | thin_book_vol | all (archive_depth) | no: no +-1 % depth live |
| L01 | l5_imbalance | all (collector) | no: needs bn_book_l5 in the bot |
| L02 | microprice_deviation | all (collector) | no: needs bid/ask quantities (bn_book_ticker has them; the bot drops them) |
| L03 | spread_predicts_vol | all (collector) | yes (bar spread_mean from bn_book_ticker) |
| X01 | cfd_basis_reversion | XAUUSDT (cfd_tick) | no: the bot reads one feature source (needs a cTrader + Binance join) |
| X02 | cfd_lead_1m | XAUUSDT (cfd_tick) | no: needs a cTrader + Binance join |
| E01 | btc_lead_1m | ETHUSDT (archive) | no: the bot reads one Binance symbol per traded symbol |
| E02 | eth_btc_ratio_reversion | ETHUSDT (archive) | no: needs a second Binance symbol |
| X01 | cfd_basis_reversion | BTCUSDT (cfd_depth) | no: needs a cTrader + Binance join |
| X02 | cfd_lead_1m | BTCUSDT (cfd_depth) | no: needs a cTrader + Binance join |

Bot work needed for any strategy other than the existing POC family:

1. A generic signal plug-in: role signals selected by key (direction / confirm / filter / size) instead of the
   hard-wired poc / range / events_z (the unmerged feat/poc-family-deploy adds a confirm_signal choice only).
2. Hold of h bars (min-hold) for horizons 5 and 15 (EXECUTION_PLAYBOOK lever 2 needs the same).
3. A filter role (entry gate on a spread / activity z).
4. New live inputs, by family: bn_agg_trade taker flow (C06-C08), bn_mark_price index / premium (C09, C10),
   bn_book_l5 / bn_book_ticker quantities (L01, L02), open interest REST poll (C14), +-1 % depth from the local
   book (C11, C15), a second feed join (Binance + cTrader for X01 / X02; BTCUSDT for ETHUSDT E01 / E02).
5. Feature parity tests (research vs live), as autotrade/parity.py does for the POC features.

Already live: returns / momentum / range features from the 10 s mids (C01-C04), realised-vol ratio (C13),
Binance spread z (L03), the XAUUSDT -> XAUUSD Binance feed (ax15m-bn uses it).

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
