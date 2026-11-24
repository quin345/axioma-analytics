# Research pipeline

Quant research over the local record store `webapp/data/axioma.db`, mainly the
5-minute table `metrics_5m` and, for the hypothesis screen, the 1-minute table `metrics_1m`
(see `docs/flat-export.md`), plus raw market data from QuestDB (the last 47 h) and Fabric SQL
`axioma-research` (everything older). It is separate from the webapp: it never imports Flask and
opens the database **read-only** (`mode=ro`), so it cannot block the cron jobs that write to it. The core
`pipeline/` never touches Kusto; only the legacy CFD-quote reader `leadlag/kusto.py` and the studies that import
it do (see "Data sources").

## Data sources

| Source | Used for | Code |
| --- | --- | --- |
| SQLite `webapp/data/axioma.db` (read-only) | bar tables `metrics_5m|1m|15m|30m|1h`, written by the `export_flat` cron (raw depth from QuestDB `ct_depth`, `EXPORT_FLAT_SOURCE=questdb` in `/etc/cron.d/axioma-flat`) | `pipeline/data.py`, `run_pipeline.py`, `run_screen.py`, `binance1m/` |
| QuestDB (`127.0.0.1:9000`, SELECT only) | recent data: `bn_*` and `ct_depth` (about 47 h), `ct_tick` (history) | `leadlag/questdb.py`, `binance5m/bars.py`, `strategy_factory/sources.py`, `binance_wide/ctick.py`, `binance_wide/live.py` |
| Fabric SQL `axioma-research` | history: `market.bn_*`, `market.ct_depth`, `market.ct_tick`, `archive.kusto_agg_dom_*` | `common/fabric.py` (chunked, parquet-cached in `output/fabric_cache`) |
| Kusto `agg_dom` (**being retired**) | CFD quotes of acgmarkets/136 and icmarketssc/41 up to the 2026-11-23 cutover | `leadlag/kusto.py`, called by `binance1m/cfd.py`, `binance_wide/run.py`, `binance_wide/confirm.py`, `binance_wide/freeze_extract.py`, `leadlag/run.py` |
| data.binance.vision archives | klines, index, premium, bookDepth, metrics, funding | `binance_wide/archive.py`, `binance1m/archive.py`, `leadlag/binance_archive.py` |

Source switch for the loaders in `common/fabric.py`: `source = questdb | fabric | auto` (env `AXIOMA_RESEARCH_SOURCE`,
CLI `--live-source`); `auto` sends a window that starts more than 44 h ago to Fabric and newer ones to QuestDB.
The Kusto path is the last fallback of `leadlag.kusto.load_cfd_day`: local parquet cache, then Fabric
`archive.kusto_agg_dom_*`, then live Kusto. Kusto `agg_dom` has had no new rows since the 2026-11-23 cutover, so a
day after that date is never found there; the replacement is `market.ct_depth` / QuestDB `ct_depth` (as
`strategy_factory/sources.py` already reads it). `binance1m/cfd.py:28` is still pinned to account 48664595.

## Layout

| Path | Purpose |
| --- | --- |
| `config.py` | `DB_PATH` (env var, then `.env`, then `webapp/data/axioma.db`) and the output folder |
| `pipeline/data.py` | Loaders: `load_metrics(path, tf)`, `load_metrics_5m` |
| `pipeline/timeframe.py` | The `5m` and `1m` presets: table, slot, VAP/POC windows, z-window, IC block, horizons |
| `pipeline/clean.py` | UTC timestamps, de-duplication, regular 5-minute grid per instrument; `has_data=0` bars become NaN |
| `pipeline/features.py` | Features that use only past data, plus `fwd_ret_{1,3,6,12}` targets (forward log returns over that many 5-minute bars) |
| `pipeline/signals.py` | Candidate signals (`sig_*`), each a trailing rolling z-score |
| `pipeline/evaluate.py` | IC / rank IC / t-stat / hit rate, quantile returns, signal autocorrelation |
| `pipeline/backtest.py` | Long/short backtest on the next-bar return, paying half the spread per trade |
| `run_pipeline.py` | End-to-end command-line run that writes to `output/` |
| `notebooks/01_data_exploration.ipynb` | Coverage and distribution checks |
| `tests/` | `unittest` tests on a synthetic database (do not need the real data) |

An instrument is (`ctid_trader_account`, `symbol_id`), the same as the `metrics_5m` primary key.

## Usage

```bash
venv/bin/pip install -r research/requirements.txt    # already in venv/
venv/bin/python research/run_pipeline.py                    # all instruments
venv/bin/python research/run_pipeline.py --symbols XAUUSD --start 2026-11-10 --threshold 1.5
venv/bin/python -m unittest discover -s research/tests -t research
```

Outputs (gitignored) go to `research/output/` (override with `--out` or `RESEARCH_OUTPUT_DIR`):
`features.parquet`, `equity.parquet`, `ic.csv`, `quantile_returns.csv`,
`signal_autocorr.csv`, `backtest_summary.csv`.

## Rules that keep results honest

- A feature at `slot_end` t uses only bars with `slot_end <= t`. A test changes future prices and checks that past features stay the same.
- Gaps are kept as NaN rows on the grid, so `shift(1)` always means 5 minutes earlier.
- The position decided at t earns `fwd_ret_1`; `fwd_ret_*` columns are targets only, never inputs.
- Costs: each change in position pays `rel_spread_mean / 2`. There is no slippage or market-impact model.

## Adding a signal

Add a function to `SIGNALS` in `pipeline/signals.py` that takes the feature frame and returns a
Series where positive means price expected up. If it needs a new input, add that feature in
`features.py` using only past data. Re-run the pipeline and compare it in `ic.csv`.

## Caveats

The history is short (a few thousand 5-minute bars on a handful of instruments), so treat IC and
Sharpe figures as exploratory. Annualisation assumes 24h trading (252 × 288 bars).

## Hypothesis studies (`studies/`)

| File | Purpose |
| --- | --- |
| `pipeline/strategies.py` | Trade-level simulators: POC reversion (maker/taker, target, stop, timeout) and threshold factor trades, with conservative fill rules |
| `studies/run_studies.py` | H1 POC reversion, H2 order-flow momentum, H3 short-term reversal: in-sample tuning → frozen out-of-sample test, random-direction benchmark, zero-cost and trend-removed checks; writes charts + `results.json` |
| `studies/build_presentation.py` | Builds a self-contained HTML slide deck (`output/studies/presentation.html`) from `results.json` |

```bash
venv/bin/python research/studies/run_studies.py
venv/bin/python research/studies/build_presentation.py
# open research/output/studies/presentation.html  (← → to navigate, F = full screen, Ctrl+P = PDF)
```

Slide numbers are read from `results.json`, so the deck updates with the data. The written interpretation
(verdicts, explanations) was written for the 2026-11-05 → 11-15 run; review it after re-running on new data.

## Hypothesis screen (`run_screen.py`)

Picks the top N hypotheses from a pre-registered set, honestly: choose on one stretch
of time, then test the picks once on a later stretch that played no part in choosing them.

| File | Purpose |
| --- | --- |
| `pipeline/hypotheses.py` | `hypotheses_for(tf)`, the hypothesis set (the 1-minute pre-registration is in its docstring): claim, mechanism, signal (positive = predicts a higher target), target (`ret` or `vol`), optional control, baseline flag |
| `pipeline/screen.py` | Split with embargo, block rank IC (partial when controlled), BH FDR, top-N selection, holdout confirmation, trade/volatility economics |
| `run_screen.py` | End-to-end run; writes `output/screen/` (5m) or `output/screen_1m/` (1m) |

```bash
# 1. Fill metrics_5m (webapp side; the cron keeps it current). A backfill older than 47 h reads Fabric:
#    the code default of --source is kusto when EXPORT_FLAT_SOURCE is unset, so name the source
cd webapp && ../venv/bin/python export_flat.py --source fabric --start 2026-11-05T08:00 --chunk-minutes 360 && cd ..
# 2. Screen
venv/bin/python research/run_screen.py            # 5-minute bars; --split 0.6 --top 3 --fdr 0.10 --block-hours 4
venv/bin/python research/run_screen.py --timeframe 1m   # 1-minute bars from metrics_1m -> output/screen_1m
venv/bin/python research/run_screen.py --timeframe 15m   # also 30m, 1h -> output/screen_15m, ...
```

### Timeframes

`--timeframe {5m,1m,15m,30m,1h}` (default `5m`) selects a preset from `pipeline/timeframe.py`. The `5m` preset is
the original screen and reproduces its outputs exactly (a regression test pins them). Per-bar counts stay
the same *in bars*; every 4-hour aggregation window becomes 1 hour on `1m`. The `15m`, `30m` and `1h`
presets follow one rule, "4h features, wider blocks", fixed before any of their data was screened: every
aggregation window stays 4 hours (POC 60 / 120 / 240 min); the z-window is 4 hours in bars but at least 12
bars (min_periods 3); only the IC block widens so that it holds at least 12 bars (`MIN_BLOCK_OBS`, unchanged).
So the `30m` and `1h` z-windows and blocks are 6 h and 12 h, not 4 h.

| Setting | `5m` | `1m` | `15m` | `30m` | `1h` |
| --- | --- | --- | --- | --- | --- |
| Source table | `metrics_5m` | `metrics_1m` | `metrics_15m` | `metrics_30m` | `metrics_1h` |
| Bar size | 5 min | 1 min | 15 min | 30 min | 60 min |
| Forward horizons (bars) | 1, 3, 6, 12 (5 / 15 / 30 / 60 min) | 1, 3, 6, 12 (1 / 3 / 6 / 12 min) | 1, 3, 6, 12 (15 min .. 3 h) | 1, 3, 6, 12 (30 min .. 6 h) | 1, 3, 6, 12 (1 h .. 12 h) |
| `ret_1/3/12`, `flow_imbalance_3`, range window | 1, 3, 12; 3; 12 bars | same bars | same bars | same bars | same bars |
| Embargo (`max(horizons)` bars) | 12 bars = 1 h | 12 bars = 12 min | 12 bars = 3 h | 12 bars = 6 h | 12 bars = 12 h |
| Rolling z-window (`*_z` features, economics signal) | 48 bars = 4 h (min_periods 12) | 60 bars = 1 h (min_periods 15) | 16 bars = 4 h (min_periods 4) | 12 bars = 6 h (min_periods 3) | 12 bars = 12 h (min_periods 3) |
| IC block | 4 h | 1 h | 4 h (16 bars) | 6 h (12 bars) | 12 h (12 bars) |
| POC windows (`poc_dist_*`) | 60 / 120 / 240 min | 15 / 30 / 60 min | 60 / 120 / 240 min | 60 / 120 / 240 min | 60 / 120 / 240 min |
| `BARS_PER_YEAR` | 252 x 24 x 12 | 252 x 24 x 60 | 252 x 24 x 4 | 252 x 24 x 2 | 252 x 24 x 1 |
| Hypothesis names | `reversal_5m`, `momentum_15m`, `momentum_1h`, `range_reversal_1h`, `poc_reversion_1h`, `poc_reversion_4h` | `reversal_1m`, `momentum_3m`, `momentum_12m`, `range_reversal_12m`, `poc_reversion_15m`, `poc_reversion_1h` | `reversal_15m`, `momentum_45m`, `momentum_3h`, `range_reversal_3h`, `poc_reversion_1h`, `poc_reversion_4h` | `reversal_30m`, `momentum_90m`, `momentum_6h`, `range_reversal_6h`, `poc_reversion_1h`, `poc_reversion_4h` | `reversal_1h`, `momentum_3h`, `momentum_12h`, `range_reversal_12h`, `poc_reversion_1h`, `poc_reversion_4h` |
| Output dir | `output/screen` | `output/screen_1m` | `output/screen_15m` | `output/screen_30m` | `output/screen_1h` |

Unchanged: the other eight hypotheses, `MIN_BLOCK_OBS` 12, `MIN_BLOCKS` 3, duplicate cut-off 0.7, FDR 0.10,
top 3, split 0.6, Bonferroni. The embargo stays `max(horizons)` bars, so it grows with the bar size (12 h on
`1h`). The 1-minute set, and later the 15m / 30m / 1h sets, were fixed before any of their data was screened
(rationale in the `pipeline/hypotheses.py` docstring). `metrics_1m` has the 5-minute schema except the VAP
columns, which are `vap_{15,30,60}m_*`; `metrics_15m`, `metrics_30m` and `metrics_1h` have the `metrics_5m`
schema (`vap_{60,120,180,240}m_*`). All screens use the same feed and days, so they are not independent
evidence, and `30m` / `1h` have few blocks on about 15 days of data.
Add a timeframe by adding a preset to `TIMEFRAMES`; every window is derived from it.

Outputs: `report.md` (the top N with discovery vs holdout evidence, then the full ranking),
`top_hypotheses.json`, `ranking.csv`, `discovery_scores.csv`, and `holdout_scores_reference.csv`
(every hypothesis on holdout, **for reference only**: picking from it would defeat the holdout).

Protocol, in order:

1. One chronological cut for all instruments (default 60% of bars with data), with a 1-hour embargo
   so no discovery target reaches into holdout.
2. Spearman IC per 4-hour block and t across blocks, because forward returns overlap. Volatility
   hypotheses use the partial rank IC with current volatility held fixed. p-values are one-sided in
   the pre-registered direction: a strong opposite result counts against a hypothesis.
3. Per hypothesis, its best horizon. A hypothesis passes discovery if BH q <= 0.10 over all
   hypothesis x horizon pairs **and** the IC has the predicted sign on every instrument. Passers rank
   first, then by t. Baselines (`vol_clustering`) are scored but never picked.
4. The picks are scored once on holdout. "confirmed" means one-sided p < 0.05 / N.
5. Return picks get a taker test on holdout (|z| > 1, hold = horizon, half spread each way); volatility
   picks get future vol in the top vs bottom signal quintile within current-vol terciles.

What the feed supports: the LPs quote fixed, symmetric ladder sizes, so depth imbalance and VWAP skew are
almost always zero and book-pressure hypotheses are left out. Signals come from the mid path, the spread,
the quote-update rate and timing. To add a hypothesis, append to `HYPOTHESES` **before** looking at results.

## Binance 5-minute screen (`run_screen_binance5m.py`)

The hypothesis screen above, run on the Binance USD-M feed that our own collector writes
(`binance-collector@<SYMBOL>`), on 5-minute UTC bars of BTCUSDT, ETHUSDT, XAUUSDT and XAUTUSDT. Same
protocol, same code (`pipeline/screen.py`, unchanged), same windows as the cTrader `5m` preset (horizons
1/3/6/12 bars, z-window 48 bars, IC block 4 h, POC windows 60/120/240 min, 12-bar embargo).

| File | Purpose |
| --- | --- |
| `binance5m/hypotheses.py` | **Pre-registration** (committed first, before any Binance bar was screened): 21 hypotheses (the 14 cTrader ideas kept or rescaled, plus 7 that only Binance can test: real signed flow, flow persistence, large trades, 5-level book imbalance, mark basis, funding, and the live ax5m-bn quote POC), the power rule, large-trade thresholds, the VAP price grid and the cost assumptions |
| `binance5m/bars.py` | 5-minute bars, aggregated in SQL (QuestDB `SAMPLE BY`, Fabric `GROUP BY`); QuestDB and Fabric merged per slot; coverage per bar; volume-at-price from real traded quantity |
| `binance5m/features.py` | `pipeline.clean` grid + `pipeline.features` + the Binance-only columns |
| `binance5m/coverage.py` | Full UTC days per symbol and the underpowered rule |
| `run_screen_binance5m.py` | Runner; writes `output/screen_bn5m/` (gitignored) |

```bash
venv/bin/python research/run_screen_binance5m.py            # refuses (exit 3) until the power rule is met
venv/bin/python research/run_screen_binance5m.py --smoke    # pipeline check on whatever exists; labelled SMOKE
venv/bin/python -m unittest discover -s research/binance5m/tests -t research
BN5M_LIVE=1 venv/bin/python -m unittest discover -s research/binance5m/tests -t research   # + read-only QuestDB check
```

Data. Per symbol and UTC day, one SQL aggregate per table: `bn_book_ticker` per 10 s (last bid/ask,
update count; on Fabric the newest row of the bucket, highest `update_id` on a tie), `bn_agg_trade` per
5 min (trades, quantity, aggressor-buy quantity from `is_buyer_maker = false`, notional, large-trade
quantity) and per 5 min x price level, `bn_book_l5` per 5 min (mean 5-level quantity imbalance over the
change rows) and `bn_mark_price` per 5 min (mean mark, index, funding). No raw ticks reach Python. From
the 10 s quotes the bar gets mid open/high/low/close, spread, annualised realised volatility and lag-1
autocorrelation of 10 s returns, exactly as `metrics_5m` is built from 10 s DOM buckets. Trade columns
use the real aggressor side: `flow_imbalance` = (buy - sell) / (buy + sell) quantity, `signed_qty`,
`vwap`, `large_flow`, `large_share`. The POC / value area follow `webapp/analytics.volume_at_price`
(60 bins, 70%) on traded quantity per price level (`poc_dist_60/120/240`), plus the live ax5m-bn
construction (10 s mids weighted by update count, `poc_dist_quote_240`); a window that starts before
the symbol's first bar is NaN.

Sources. `--source auto|questdb|fabric` (default env `AXIOMA_RESEARCH_SOURCE`, else auto): a day chunk
that starts more than 44 h ago goes to Fabric `market.bn_*`, newer ones to QuestDB; if the routed source
covers the chunk only partly, the other is read too. Per 5-minute slot the source with more book-ticker
updates plus trades wins (ties: QuestDB), so no slot is counted twice or built from two halves. Fabric
chunks older than 48 h are cached as parquet (`output/fabric_cache`, `common/fabric.py`). On an
overlapping window QuestDB and Fabric gave identical bars (checked 2026-11-22, BTCUSDT and XAUUSDT).
First real run: Fabric's 10 s quote query costs about 35 s per BTCUSDT day before caching.

Underpowered rule (pre-registered). Every symbol needs >= 10 full UTC days (a day is full when it has
ended and >= 283 of its 288 bars have data). Below that the runner writes only `coverage_daily.csv`,
`coverage.json`, `bars.parquet` and `UNDERPOWERED.md` ("N full UTC days of 10 needed", the date the rule
is first met if collection stays complete) and exits 3: nothing is ranked or confirmed. `--smoke` runs
the whole machinery anyway, into `output/screen_bn5m/smoke/`, every file named `SMOKE_*` and bannered
"not evidence". With collection starting 2026-11-21 (BTCUSDT 08:39, ETHUSDT 13:43 UTC), the first valid
run is 2026-12-02 00:00 UTC.

Net of costs (BTCUSDT, holdout, reported for return picks and for the live ax5m-bn rule, never used to
pick): gross, Binance taker (half the Binance spread each way + 4.5 bp fee each way, assumed regular
tier) and ax5m-bn on the CFD (0.91 bp per round trip, the cTrader BTCUSD spread of the account the bots
trade; Binance prices stand in for the CFD's, so indicative only).

## 1-minute strategy factory (`strategy_factory/`)

One run per symbol (XAUUSDT, ETHUSDT, BTCUSDT): 20 pre-registered hypotheses on 1-minute bars -> top 3 -> a strategy
`SYMBOL-strat-name` with a backtest on Binance taker and cTrader CFD costs -> a card in `strategy_catalog/`.
Pre-registration `strategy_factory/PREREGISTRATION.md` (locked), usage and layout `strategy_factory/README.md`,
data limits `docs/STRATEGY_FACTORY_DATA.md`. It reads QuestDB for recent data and Fabric for history, not Kusto. CLI: `python -m research.strategy_factory run --symbol BTCUSDT [--dry-run]`.

## Publishing to the webapp (`/research/`)

`studies/build_report.py` writes a static site to `research/site/` (gitignored): `index.html`,
`report.css`, `charts/`, `slides.html` and `data/`. Flask serves it at `/research/` behind the same
pilot login as the terminal. It's linked from the landing page header and footer and from the
terminal's **Research** tab. Signed-out visitors are sent to the standalone `/login` page, which returns them to the report after sign-in.

`/research/` is an index of research items (title, one-line summary, date, link). Each item is its own page:

| Item | Page | Inputs |
| --- | --- | --- |
| 5-minute hypothesis screen (plus the older POC study if `results.json` exists) | `site/screen-5m/index.html` | `output/screen/`, `output/studies/` |
| 1-minute hypothesis screen | `site/screen-1m/index.html` | `output/screen_1m/` |

An item page holds its top picks, full ranking, method, `charts/`, `slides.html` and downloads in `data/`
(`data/screen/` for the screen files). Text, counts and windows are read from the results, and the 1-minute page adds a
"What changed vs the 5-minute screen" table. A build rewrites every item whose outputs exist, leaves the other
items as they are (an item whose outputs are missing is never deleted), and rebuilds the index from the item
pages on disk. It exits non-zero and leaves the site untouched if no item has outputs. Pages link to each
other relatively, so link to `/research/screen-1m/index.html` (the Flask route serves files, not directory indexes).

```bash
venv/bin/python research/run_screen.py
venv/bin/python research/run_screen.py --timeframe 1m
venv/bin/python research/studies/build_report.py   # live immediately, no restart needed
# optional, adds the older study sections and slide deck:
venv/bin/python research/studies/run_studies.py
venv/bin/python research/studies/build_presentation.py
```

## Fabric reads (P7c)

`common/fabric.py` reads Fabric SQL `axioma-research` (chunked, parquet-cached, retried). The live/QuestDB/Kusto
loaders (`leadlag.questdb`, `leadlag.kusto`, `binance_wide.ctick`, `binance_wide.live`, `binance1m`) take
`source="questdb"|"fabric"|"auto"` (env `AXIOMA_RESEARCH_SOURCE`, CLI `--live-source`); auto = Fabric for data older
than 44 h. Equivalence gate: `nice -n 10 venv/bin/python research/common/equiv_check.py`. Sealed-confirmation
deviation and the frozen extract: `binance_wide/DEVIATION_fabric.md`, `binance_wide/FROZEN_MANIFEST.json`.

Other studies with their own README: `leadlag/README.md` (lead-lag between brokers and Binance), `binance1m/README.md`
(1-minute bot hypotheses), `binance_wide/README.md` (Binance-wide hypotheses for the XAUUSD CFD),
`strategy_factory/README.md`.
