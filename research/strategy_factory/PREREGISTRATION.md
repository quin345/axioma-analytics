# Pre-registration: 1-minute strategy factory (sf1m-v1.1)

Fixed **2026-11-22 (UTC)** and committed before any feature/target relation below was computed on real data.
The machine-readable version is `registry.py` (the authority if the two differ); `prereg.lock` holds the
SHA-256 of both files and every run refuses to start if they changed (a `--dry-run` is labelled and never
written to the catalog). Changes after the lock: a new version in `registry.CHANGES`, a new lock, a new run id.

**Amendment sf1m-v1.1 (2026-11-22 19:20 UTC, before any run):** v1 sealed the forward window for everything, which left the collector and cfd_depth tiers no data at all. v1.1 seals it for the archive / cfd_tick tiers and the strategy backtest only (registry.CHANGES). Nothing else changed.

## 1. What was known before registration

* Findings in force (docs/SYSTEM_MAP.md section 9): Binance and the XAUUSD CFD carry one price; Binance activity
  predicts the next minute's CFD quote rate and realised volatility, not its direction; no direction effect
  survived the ~0.2 bp icmarketssc XAUUSD round trip; the 1-minute POC-reversion bot loses ~0.8-1.05 bp/trade.
* research/binance_wide used XAUUSDT archives and icmarketssc ct_tick 2025-12-11 .. 2026-10-31 with CFD targets
  (discovery to 07-31, validation 08-02 .. 10-31). **Disclosure:** this registration screens the XAUUSDT *perp*
  (a different target) on an overlapping calendar, so its XAUUSDT discovery and validation windows are not
  naive; its test window (10-02 .. 11-19) overlaps binance_wide validation for one month. BTCUSDT was used there
  only as a cross-asset feature for gold; ETHUSDT was never screened. The truly unseen data is the forward window
  (2026-11-20 on), sealed here for a later confirmation.
* Only descriptive numbers were looked at before registration: row counts and first/last timestamps per table and
  symbol (docs/STRATEGY_FACTORY_DATA.md) and the trade warehouse cost inputs (section 7).

## 2. Data tiers and the minimum sample (refusal rule)

| Tier | Source | History | On the fixed split? |
|---|---|---|---|
| archive | data.binance.vision 1m klines, indexPriceKlines, markPriceKlines, premiumIndexKlines | 2025-12 .. yesterday | yes |
| archive_depth | data.binance.vision bookDepth (+-1..5 % notional, ~30 s) | XAUUSDT since 2025-12-11 (cached); BTC/ETH downloadable | yes |
| archive_metrics | data.binance.vision metrics (OI, long/short), 5 min, usable at X + 6 min | as above | yes |
| cfd_tick | Fabric market.ct_tick, icmarketssc XAUUSD (41) bid/ask | 2025-12-11 .. today | yes (XAUUSDT only) |
| cfd_depth | agg_dom / market.ct_depth / QuestDB ct_depth, icmarketssc BTCUSD (48664595/10026; 48449283/114) | since 2026-11-20 | no |
| collector | bn_book_ticker, bn_book_l5 (QuestDB 47 h, Fabric market.bn_*) | since 2026-11-20 (XAU) / 11-21 (BTC, ETH) | no |

A **valid day** for a hypothesis is a UTC day with >= 600 one-minute bars on which its feature, its target at
all three horizons and its controls are finite. A hypothesis is scored only if it has >= 40 valid days in
discovery, >= 15 in validation and >= 15 in test. Tiers that start after the discovery window (collector,
cfd_depth) are scored only once they hold >= 70 valid days, on their own chronological split (first 40 valid
days discovery, 1-day embargo, next 15 validation, 1-day embargo, rest test). Below the minimum the hypothesis
is **not scored**, is marked `insufficient_sample` with its day counts and the earliest date the rule can be met
if collection stays complete, and can never enter the top 3. At registration all L01-L03 hypotheses and the
BTCUSDT X01/X02 are below the minimum (1-2 days of history): they are registered now so that the rule, not a
later choice, decides when they are scored.

## 3. Split (fixed calendar, UTC days, inclusive)

| Segment | Days | Use |
|---|---|---|
| warm-up | 3 days before discovery | rolling windows only |
| discovery | 2025-12-11 .. 2026-07-31 | score all 20, BH, pick |
| embargo | 2026-08-01 | - |
| validation (holdout V) | 2026-08-02 .. 2026-09-30 | one test per pick at the frozen cell: sign veto |
| embargo | 2026-10-01 | - |
| test (holdout T) | 2026-10-02 .. 2026-11-19 | backtest of the frozen strategy only |
| forward (sealed) | 2026-11-20 .. | not read for archive / cfd_tick hypotheses or the strategy backtest; later confirmation. The collector and cfd_depth tiers exist only here and use their own split (section 2); the Binance spread cost input is measured here |

The longest horizon (15 min) and the longest rolling window (1440 bars) are far below the 1-day embargo.

## 4. Targets, controls, statistic

* Price = the Binance perp 1-minute close (trade price). `ret` target at horizon h: 1e4 (log close[t+h] - log
  close[t]) in bp. `vol` target: the sum of absolute 1-minute returns over t+1 .. t+h (bp).
* Horizons h = 1, 5, 15 bars.
* Controls: direction hypotheses `ctl_ret_1` and `ctl_ret_5` (own last 1- and 5-minute returns; C01 has none
  because it *is* ret_1); volatility / spread hypotheses `ctl_rv_15` (mean absolute 1-minute return over the
  last 15 bars) and `ctl_seas` (mean absolute 1-minute return at the same UTC hour over the previous 20 days).
* Cell = hypothesis x horizon. Statistic: partial Spearman IC per 1-hour block (residuals of feature and target on
  the controls, >= 12 observations per block), averaged by UTC day; t across days (day clusters); one-sided p in
  the registered direction (research/binance_wide/stats.panel_test). Reported with every cell: raw IC, hour-block
  t, and the Newey-West HAC slope t (lags h + 1), because the block statistic is biased for features that are
  slow within an hour (binance_wide finding).
* Hypothesis p = Simes over its three horizons. Benjamini-Hochberg at q = 0.10 over the scored hypotheses of the
  symbol (the baseline B00 vol_clustering is scored and reported, never counted or picked).

## 5. Selection: the top 3

1. **Pass discovery:** BH q <= 0.10 **and** at the best cell (highest t in the registered direction) the IC is
   positive **and** the HAC slope t is positive (same sign; guards the slow-feature artefact).
2. **Pass validation (veto):** at the frozen best cell, validation partial IC > 0 with one-sided p < 0.05.
   "Confirmed" (p < 0.05/3) is reported, not required.
3. **Redundancy:** a candidate whose feature has abs Spearman rho >= 0.70 with an earlier pick (discovery rows,
   200,000-row sample, seed 20261122) is skipped; the next candidate takes its place.
4. **Order of picks:** pick 1 = the best surviving **direction** hypothesis (survivor = passes 1 and 2); picks 2
   and 3 = the next best survivors of any family, non-redundant. "Best" = higher discovery day-cluster t at the
   best cell; ties: higher validation t, then registry order.
5. **No direction survivor:** the top 3 are the three best survivors (or fewer), the strategy is **NO EDGE -
   not deployable**, a card is still written (nothing is cherry-picked from the test window, and no hypothesis
   outside the survivors is promoted).
6. Insufficient-sample hypotheses are never candidates.

## 6. Strategy construction (roles, like ctrader_autotrade DESIGN.md section 1)

* **direction** = pick 1. z = rolling z of its feature over 60 bars (min 15, ddof 1), oriented by the registered
  sign. Enter when abs(z) > entry_z on side sign(z).
* Picks 2 and 3 get roles by family: a direction hypothesis -> **confirm** (enter only when the sign of its z
  agrees with the side); a spread hypothesis -> **filter** (no entry when its z > 2); a volatility or activity
  hypothesis -> **size** (half size when its z > 2, as the bot's vol_shrink_z). If both picks map to the same
  role, the higher-ranked one takes it and the other is **journal** (recorded with every trade, no effect), as
  the bot journals range_reversal.
* Hold = the direction pick's frozen horizon h bars. Same-side signal while holding = rollover (exit time moves
  to now + h); opposite signal = flip (exit and enter); no signal at the exit time = time exit.
* Protective stop: max(4 x sigma_bar x price, 3 x spread), sigma_bar = median per-bar volatility of the last 12
  bars (Parkinson range estimate from the bar high/low; the bot uses 10 s returns), capped at 200 bp, 60 bp
  fallback. Checked against the bar high/low of the traded price path; a stopped trade exits at the stop price.
* entry_z is the only free parameter: chosen on **discovery only** from (1.0, 1.5, 2.0, 2.5), the highest primary-
  path net bp/trade among values with >= 300 discovery trades (if none qualifies: 1.0). Validation and test
  results are then computed once with that value.

## 7. Backtest and costs (bp of notional)

Performance is reported on **test only** for the verdict; discovery and validation results are shown for context.

* **Path a, Binance USD-M taker:** 4.5 bp fee per side (regular tier with BNB discount; 5.0 reported as
  sensitivity) + half the quoted spread per side; spread = median relative quoted spread of the collected
  bn_book_ticker (all collected days at run time; fallback one tick); fills at the 1-minute close.
* **Path b, cTrader icmarketssc CFD (what the bots trade):** XAUUSD: the CFD mid path from ct_tick 10 s quotes
  (entry and exit at the CFD mid at the bar close, half the CFD spread of that bar paid each side), commission
  0.89 bp per round trip (median of 63 journalled XAUUSD trades). BTCUSD: Binance price path as proxy, spread
  0.84 bp per round trip (median journalled entry spread, 386 trades; 1.35 bp mean quoted spread at fills reported
  as sensitivity), commission 0. ETHUSD (icmarketssc symbol 10029): proxy price path, spread 17.6 bp per round
  trip (57 journalled trades), commission 0.
* Path b on XAUUSD trades only while the CFD quotes: no entry on a bar without a CFD quote at its close or within
  10 minutes before a CFD closure (bot no_entry_before_close_min); an open position is closed at the last CFD quote
  before a closure. Signals always come from the perp.
* Both paths: + 0.42 bp per round trip execution-delay allowance (ax1m measured entry delay); path b adds the
  journalled slippage (BTCUSD 0.17, ETHUSD 1.03, XAUUSD uses 0.17).
* Metrics: trades, gross and net bp/trade (size-weighted), hit rate, Sharpe per trade, daily Sharpe (annualised
  with 365 days for crypto, 252 for gold), max drawdown (bp, cumulative), turnover (trades and round-trip
  notional per day), stops share, by-day and by-month stability (share of positive days), and a **day-block
  bootstrap** (2000 draws) 90 % CI of the mean net bp/trade and of the mean daily net.

## 8. Verdict

* **DEPLOYABLE (demo forward test)**: a direction pick exists, and on the primary path (XAUUSDT, BTCUSDT: CFD;
  ETHUSDT: Binance) the test mean net bp/trade > 0 with the one-sided 90 % bootstrap lower bound > 0, and the
  validation mean net > 0.
* **FORWARD-TEST CANDIDATE**: a direction pick exists and test mean net > 0, but the bound is <= 0 or validation
  is not positive.
* **NOT DEPLOYABLE**: no direction pick (NO EDGE), or test mean net <= 0.
* Independent of the grade, the card lists every feature the live bot cannot compute yet ("needs bot work");
  a strategy that needs bot work cannot be deployed until that work is done.

## 9. Naming

SYMBOL-strat-name, where strat-name = the role slugs in role order direction, confirm, filter, size joined by
hyphens (journal roles omitted), e.g. `XAUUSDT-flow15-idxld-actv`. No direction pick: `noedge` followed by the
survivor slugs (or `none`). If the catalog already holds that name from a different run, `-r2`, `-r3` ... is
appended. Lowercase a-z, 0-9 and hyphens; the symbol stays uppercase. Slugs are fixed in registry.py.

## 10. Hypotheses

Generated from registry.py (20 per symbol). Sign +1 = the feature as written predicts a higher target.

<!-- tables:begin -->
### XAUUSDT

| Key | Name | Family | Feature formula | Target | h | Sign | Controls | Tier | Min sample | Live bot |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | reversal_1m (rev1) | direction | -ret_1, ret_1 = 1e4 * (log close_t - log close_t-1) | ret | 1, 5, 15 | +1 | - | archive | 40/15/15 valid days | yes (mid returns from 10 s buckets) |
| C02 | momentum_15m (mom15) | direction | ret_15 | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes |
| C03 | momentum_60m (mom60) | direction | ret_60 | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes |
| C04 | range_reversal_60m (rng60) | direction | -(2 (close - low_60) / (high_60 - low_60) - 1) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes (range_reversal_12m exists; a 60-bar window needs a parameter) |
| C05 | poc_reversion_60m (poc60) | direction | -(close - POC_60) / (VA_high_60 - VA_low_60); VAP of typical price weighted by volume, 60 bins, 70 % | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | partly: the bot builds the POC from quote-update-weighted 10 s mids, not traded volume |
| C06 | taker_flow_1m (flow1) | direction | (2 taker_buy_volume - volume) / volume over the last bar | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade in the bot |
| C07 | taker_flow_15m (flow15) | direction | (2 sum taker_buy_volume - sum volume) / sum volume over 15 bars | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade in the bot |
| C08 | unabsorbed_flow_15m (absorb) | direction | z_1440(flow_15) - z_1440(ret_15) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade |
| C09 | premium_reversion (prem) | direction | -z_240(premium index close) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_mark_price (index / premium) in the bot |
| C10 | index_lead_1m (idxld) | direction | ret_1(index) - ret_1(perp) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_mark_price index_px in the bot |
| C11 | depth_imbalance_1pct (dimb) | direction | (N_bid_1% - N_ask_1%) / (N_bid_1% + N_ask_1%), last bookDepth snapshot before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive_depth | 40/15/15 valid days | no: bot has no depth beyond L1 on Binance (bn_book_l5 is 5 levels, not +-1 %) |
| C12 | activity_predicts_vol (actv) | volatility | z_60(log(1 + trade count)) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive | 40/15/15 valid days | partly: the bot's events_z counts quote updates, not trades (proxy available now) |
| C13 | vol_regime_shift (vreg) | volatility | log(rv_15 / rv_240), rv_n = mean abs 1m return over n bars | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive | 40/15/15 valid days | yes (realised_vol_pct per bar) |
| C14 | oi_shock_vol (oiv) | volatility | z_1440(abs(OI_X - OI_X-5min)), metrics row X usable from X + 6 min | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive_metrics | 40/15/15 valid days | no: open interest is not collected live (REST poll needed) |
| C15 | thin_book_vol (thin) | volatility | -z_1440(log(N_bid_1% + N_ask_1%)) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive_depth | 40/15/15 valid days | no: no +-1 % depth live |
| L01 | l5_imbalance (l5imb) | direction | (bid_qty_sum_5 - ask_qty_sum_5) / (bid_qty_sum_5 + ask_qty_sum_5), last bn_book_l5 row before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | collector | 70 valid days (own split) | no: needs bn_book_l5 in the bot |
| L02 | microprice_deviation (micro) | direction | (microprice - mid) / (ask - bid), last bn_book_l5 row before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | collector | 70 valid days (own split) | no: needs bid/ask quantities (bn_book_ticker has them; the bot drops them) |
| L03 | spread_predicts_vol (sprv) | spread | z_60(mean relative quoted spread of the bar, 10 s last quotes) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | collector | 70 valid days (own split) | yes (bar spread_mean from bn_book_ticker) |
| X01 | cfd_basis_reversion (cfdbs) | direction | -z_240(1e4 (log perp close - log CFD mid at T)) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | cfd_tick | 40/15/15 valid days | no: the bot reads one feature source (needs a cTrader + Binance join) |
| X02 | cfd_lead_1m (cfdld) | direction | ret_1(CFD mid) - ret_1(perp) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | cfd_tick | 40/15/15 valid days | no: needs a cTrader + Binance join |

### ETHUSDT

| Key | Name | Family | Feature formula | Target | h | Sign | Controls | Tier | Min sample | Live bot |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | reversal_1m (rev1) | direction | -ret_1, ret_1 = 1e4 * (log close_t - log close_t-1) | ret | 1, 5, 15 | +1 | - | archive | 40/15/15 valid days | yes (mid returns from 10 s buckets) |
| C02 | momentum_15m (mom15) | direction | ret_15 | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes |
| C03 | momentum_60m (mom60) | direction | ret_60 | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes |
| C04 | range_reversal_60m (rng60) | direction | -(2 (close - low_60) / (high_60 - low_60) - 1) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes (range_reversal_12m exists; a 60-bar window needs a parameter) |
| C05 | poc_reversion_60m (poc60) | direction | -(close - POC_60) / (VA_high_60 - VA_low_60); VAP of typical price weighted by volume, 60 bins, 70 % | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | partly: the bot builds the POC from quote-update-weighted 10 s mids, not traded volume |
| C06 | taker_flow_1m (flow1) | direction | (2 taker_buy_volume - volume) / volume over the last bar | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade in the bot |
| C07 | taker_flow_15m (flow15) | direction | (2 sum taker_buy_volume - sum volume) / sum volume over 15 bars | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade in the bot |
| C08 | unabsorbed_flow_15m (absorb) | direction | z_1440(flow_15) - z_1440(ret_15) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade |
| C09 | premium_reversion (prem) | direction | -z_240(premium index close) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_mark_price (index / premium) in the bot |
| C10 | index_lead_1m (idxld) | direction | ret_1(index) - ret_1(perp) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_mark_price index_px in the bot |
| C11 | depth_imbalance_1pct (dimb) | direction | (N_bid_1% - N_ask_1%) / (N_bid_1% + N_ask_1%), last bookDepth snapshot before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive_depth | 40/15/15 valid days | no: bot has no depth beyond L1 on Binance (bn_book_l5 is 5 levels, not +-1 %) |
| C12 | activity_predicts_vol (actv) | volatility | z_60(log(1 + trade count)) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive | 40/15/15 valid days | partly: the bot's events_z counts quote updates, not trades (proxy available now) |
| C13 | vol_regime_shift (vreg) | volatility | log(rv_15 / rv_240), rv_n = mean abs 1m return over n bars | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive | 40/15/15 valid days | yes (realised_vol_pct per bar) |
| C14 | oi_shock_vol (oiv) | volatility | z_1440(abs(OI_X - OI_X-5min)), metrics row X usable from X + 6 min | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive_metrics | 40/15/15 valid days | no: open interest is not collected live (REST poll needed) |
| C15 | thin_book_vol (thin) | volatility | -z_1440(log(N_bid_1% + N_ask_1%)) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive_depth | 40/15/15 valid days | no: no +-1 % depth live |
| L01 | l5_imbalance (l5imb) | direction | (bid_qty_sum_5 - ask_qty_sum_5) / (bid_qty_sum_5 + ask_qty_sum_5), last bn_book_l5 row before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | collector | 70 valid days (own split) | no: needs bn_book_l5 in the bot |
| L02 | microprice_deviation (micro) | direction | (microprice - mid) / (ask - bid), last bn_book_l5 row before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | collector | 70 valid days (own split) | no: needs bid/ask quantities (bn_book_ticker has them; the bot drops them) |
| L03 | spread_predicts_vol (sprv) | spread | z_60(mean relative quoted spread of the bar, 10 s last quotes) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | collector | 70 valid days (own split) | yes (bar spread_mean from bn_book_ticker) |
| E01 | btc_lead_1m (btcld) | direction | ret_1(BTCUSDT) - ret_1(ETHUSDT) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: the bot reads one Binance symbol per traded symbol |
| E02 | eth_btc_ratio_reversion (ebrev) | direction | -z_240(log ETH close - log BTC close) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs a second Binance symbol |

### BTCUSDT

| Key | Name | Family | Feature formula | Target | h | Sign | Controls | Tier | Min sample | Live bot |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | reversal_1m (rev1) | direction | -ret_1, ret_1 = 1e4 * (log close_t - log close_t-1) | ret | 1, 5, 15 | +1 | - | archive | 40/15/15 valid days | yes (mid returns from 10 s buckets) |
| C02 | momentum_15m (mom15) | direction | ret_15 | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes |
| C03 | momentum_60m (mom60) | direction | ret_60 | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes |
| C04 | range_reversal_60m (rng60) | direction | -(2 (close - low_60) / (high_60 - low_60) - 1) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | yes (range_reversal_12m exists; a 60-bar window needs a parameter) |
| C05 | poc_reversion_60m (poc60) | direction | -(close - POC_60) / (VA_high_60 - VA_low_60); VAP of typical price weighted by volume, 60 bins, 70 % | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | partly: the bot builds the POC from quote-update-weighted 10 s mids, not traded volume |
| C06 | taker_flow_1m (flow1) | direction | (2 taker_buy_volume - volume) / volume over the last bar | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade in the bot |
| C07 | taker_flow_15m (flow15) | direction | (2 sum taker_buy_volume - sum volume) / sum volume over 15 bars | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade in the bot |
| C08 | unabsorbed_flow_15m (absorb) | direction | z_1440(flow_15) - z_1440(ret_15) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_agg_trade |
| C09 | premium_reversion (prem) | direction | -z_240(premium index close) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_mark_price (index / premium) in the bot |
| C10 | index_lead_1m (idxld) | direction | ret_1(index) - ret_1(perp) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive | 40/15/15 valid days | no: needs bn_mark_price index_px in the bot |
| C11 | depth_imbalance_1pct (dimb) | direction | (N_bid_1% - N_ask_1%) / (N_bid_1% + N_ask_1%), last bookDepth snapshot before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | archive_depth | 40/15/15 valid days | no: bot has no depth beyond L1 on Binance (bn_book_l5 is 5 levels, not +-1 %) |
| C12 | activity_predicts_vol (actv) | volatility | z_60(log(1 + trade count)) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive | 40/15/15 valid days | partly: the bot's events_z counts quote updates, not trades (proxy available now) |
| C13 | vol_regime_shift (vreg) | volatility | log(rv_15 / rv_240), rv_n = mean abs 1m return over n bars | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive | 40/15/15 valid days | yes (realised_vol_pct per bar) |
| C14 | oi_shock_vol (oiv) | volatility | z_1440(abs(OI_X - OI_X-5min)), metrics row X usable from X + 6 min | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive_metrics | 40/15/15 valid days | no: open interest is not collected live (REST poll needed) |
| C15 | thin_book_vol (thin) | volatility | -z_1440(log(N_bid_1% + N_ask_1%)) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | archive_depth | 40/15/15 valid days | no: no +-1 % depth live |
| L01 | l5_imbalance (l5imb) | direction | (bid_qty_sum_5 - ask_qty_sum_5) / (bid_qty_sum_5 + ask_qty_sum_5), last bn_book_l5 row before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | collector | 70 valid days (own split) | no: needs bn_book_l5 in the bot |
| L02 | microprice_deviation (micro) | direction | (microprice - mid) / (ask - bid), last bn_book_l5 row before T | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | collector | 70 valid days (own split) | no: needs bid/ask quantities (bn_book_ticker has them; the bot drops them) |
| L03 | spread_predicts_vol (sprv) | spread | z_60(mean relative quoted spread of the bar, 10 s last quotes) | vol | 1, 5, 15 | +1 | ctl_rv_15, ctl_seas | collector | 70 valid days (own split) | yes (bar spread_mean from bn_book_ticker) |
| X01 | cfd_basis_reversion (cfdbs) | direction | -z_240(1e4 (log perp close - log CFD mid at T)) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | cfd_depth | 70 valid days (own split) | no: needs a cTrader + Binance join |
| X02 | cfd_lead_1m (cfdld) | direction | ret_1(CFD mid) - ret_1(perp) | ret | 1, 5, 15 | +1 | ctl_ret_1, ctl_ret_5 | cfd_depth | 70 valid days (own split) | no: needs a cTrader + Binance join |

Baseline (all symbols, scored, never picked): B00 vol_clustering: High volatility now means high volatility next (baseline: scored, never picked, not one of the 20).
<!-- tables:end -->
