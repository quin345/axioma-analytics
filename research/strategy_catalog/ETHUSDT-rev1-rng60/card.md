# ETHUSDT-rev1-rng60

**Deploy status: DEPLOYABLE** (forward test / discretionary). Research verdict: no edge after costs - test net -8.11 bp/trade on binance (1295 trades), 90% lower bound -8.86, validation net -10.18; test net <= 0 after costs

Run `ETHUSDT-20261122T184943Z` (2026-11-22T18:49:43Z), pre-registration sf1m-v1.1 sha256 `83e3f7e2e91b` (lock ok: True), commit `22fe127`.

## Data window

* discovery: 2025-12-11 .. 2026-07-31
* embargo_1: 2026-08-01 .. 2026-08-01
* validation: 2026-08-02 .. 2026-09-30
* embargo_2: 2026-10-01 .. 2026-10-01
* test: 2026-10-02 .. 2026-11-19
* forward: 2026-11-20 .. None

## Top 3 and roles

| Rank | Key | Hypothesis | Role | h | Disc pIC (t) | q | Val pIC (t, p) | Test pIC (t) |
|---|---|---|---|---|---|---|---|---|
| 1 | C01 | reversal_1m | direction | 15 | +0.0936 (+64.11) | 0.000 | +0.0951 (+26.71, 0.000) | +0.0999 (+26.05) |
| 2 | C04 | range_reversal_60m | confirm | 5 | +0.2317 (+61.12) | 0.000 | +0.2294 (+28.38, 0.000) | +0.2294 (+31.73) |
| 3 | C05 | poc_reversion_60m | journal | 5 | +0.1544 (+40.59) | 0.000 | +0.1520 (+19.45, 0.000) | +0.1590 (+23.87) |

## Strategy

hold 15 bars, entry_z 2.5 (chosen on discovery), z over 60 bars, stop 4.0 x sigma_bar, size x0.5 when z_size > 2.0, filter z > 2.0, primary path binance.

## Backtest (size-weighted bp per trade; test = the verdict window)

| Path | Segment | Trades | Gross | Net | Net 90% lower | Hit | Sharpe/day (ann) | Max DD | Trades/day | Stops |
|---|---|---|---|---|---|---|---|---|---|---|
| binance | discovery | 6866 | +0.46 | -9.02 | -9.56 | 0.32 | -25.64 | 62109 | 29.5 | 0.49 |
| binance | validation | 1663 | -0.70 | -10.18 | -10.89 | 0.26 | -41.93 | 16937 | 27.7 | 0.53 |
| binance | test | 1295 | +1.37 | -8.11 | -8.86 | 0.31 | -34.94 | 10519 | 26.4 | 0.49 |
| binance | test_fee_5bp | 1295 | +1.37 | -9.11 | -9.86 | 0.29 | -38.78 | 11806 | 26.4 | 0.49 |
| cfd | discovery | 6866 | +0.46 | -18.59 | -19.13 | 0.21 | -49.79 | 127718 | 29.5 | 0.49 |
| cfd | validation | 1663 | -0.70 | -19.75 | -20.46 | 0.14 | -65.19 | 32843 | 27.7 | 0.53 |
| cfd | test | 1295 | +1.37 | -17.68 | -18.43 | 0.19 | -65.45 | 22898 | 26.4 | 0.49 |

## All 20 hypotheses (discovery best cell; validation at that cell)

| Key | Name | Family | Tier | Status | Valid days d/v/t | h | Disc pIC (t, HAC t) | q | Val pIC (t, p) | Pass d / v |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | reversal_1m | direction | archive | scored | 233/60/49 | 15 | +0.0936 (+64.11, +1.53) | 0.000 | +0.0951 (+26.71, 0.000) | y / y |
| C02 | momentum_15m | direction | archive | scored | 233/60/49 | 1 | -0.0490 (-31.21, +0.81) | 1.000 | -0.0497 (-18.25, 1.000) | n / n |
| C03 | momentum_60m | direction | archive | scored | 233/60/49 | 1 | -0.0917 (-61.39, -0.50) | 1.000 | -0.1013 (-31.18, 1.000) | n / n |
| C04 | range_reversal_60m | direction | archive | scored | 233/60/49 | 5 | +0.2317 (+61.12, +0.04) | 0.000 | +0.2294 (+28.38, 0.000) | y / y |
| C05 | poc_reversion_60m | direction | archive | scored | 233/60/49 | 5 | +0.1544 (+40.59, +0.75) | 0.000 | +0.1520 (+19.45, 0.000) | y / y |
| C06 | taker_flow_1m | direction | archive | scored | 233/60/49 | 1 | -0.0020 (-1.01, +2.35) | 1.000 | +0.0017 (+0.37, 0.357) | n / n |
| C07 | taker_flow_15m | direction | archive | scored | 233/60/49 | 5 | -0.0938 (-23.57, -0.97) | 1.000 | -0.1039 (-15.59, 1.000) | n / n |
| C08 | unabsorbed_flow_15m | direction | archive | scored | 233/60/49 | 5 | +0.0007 (+0.15, -1.92) | 1.000 | -0.0088 (-1.17, 0.877) | n / n |
| C09 | premium_reversion | direction | archive | scored | 232/60/49 | 5 | +0.0196 (+6.85, +0.95) | 0.000 | +0.0472 (+6.74, 0.000) | y / y |
| C10 | index_lead_1m | direction | archive | scored | 232/60/49 | 15 | +0.0009 (+0.96, +1.86) | 0.692 | +0.0100 (+4.48, 0.000) | n / n |
| C11 | depth_imbalance_1pct | direction | archive_depth | scored | 233/60/47 | 5 | +0.1814 (+37.37, +1.30) | 0.000 | +0.1539 (+10.03, 0.000) | y / y |
| C12 | activity_predicts_vol | volatility | archive | scored | 233/60/49 | 1 | +0.0580 (+29.74, +38.82) | 0.000 | +0.0747 (+18.09, 0.000) | y / y |
| C13 | vol_regime_shift | volatility | archive | scored | 233/60/49 | 5 | -0.3935 (-85.23, -21.88) | 1.000 | -0.3720 (-73.86, 1.000) | n / n |
| C14 | oi_shock_vol | volatility | archive_metrics | scored | 233/60/49 | 1 | +0.0677 (+24.24, -3.40) | 0.000 | +0.0628 (+13.34, 0.000) | n / n |
| C15 | thin_book_vol | volatility | archive_depth | scored | 233/60/47 | 1 | +0.0368 (+18.12, +3.59) | 0.000 | +0.0382 (+9.05, 0.000) | y / y |
| L01 | l5_imbalance | direction | collector | insufficient_sample | 1 (late tier; eligible 2027-01-30) | - | - (-, -) | - | - (-, -) | n / n |
| L02 | microprice_deviation | direction | collector | insufficient_sample | 1 (late tier; eligible 2027-01-30) | - | - (-, -) | - | - (-, -) | n / n |
| L03 | spread_predicts_vol | spread | collector | insufficient_sample | 0 (late tier; eligible 2027-02-01) | - | - (-, -) | - | - (-, -) | n / n |
| E01 | btc_lead_1m | direction | archive | scored | 233/60/49 | 5 | -0.0035 (-1.94, +2.60) | 1.000 | +0.0006 (+0.18, 0.428) | n / n |
| E02 | eth_btc_ratio_reversion | direction | archive | scored | 233/60/49 | 5 | +0.1485 (+30.47, +0.90) | 0.000 | +0.1565 (+16.29, 0.000) | y / y |
| B00 | vol_clustering | volatility | archive | scored | 233/60/49 | 1 | -0.0085 (-4.00, +70.54) | - | +0.0187 (+3.94, 0.000) | n / n |

## Deployability

* bot gap (information, not a gate): journal C05 poc_reversion_60m: journal only, logged as null in the bot's journal (needs traded volume per 1m bar; the bot's bars carry quote-update counts of 10 s mids)
* live today: direction C01 reversal_1m: computed live from the bot's 1-minute bars
* live today: confirm C04 range_reversal_60m: computed live from the bot's 1-minute bars
* live today: hold 15 bars, z-window 60 bars, Parkinson stop: bot keys hold_bars, zwindow_bars, stop_sigma
* live today: signal feed: Binance ETHUSDT as a [signal] source (deploy form: Binance source)
* live today: input: the bot's 1-minute bars are built from 10 s mid buckets, the research used trade klines (docs/STRATEGY_ARTIFACTS.md, Input differences: range_reversal_60m differs most)

## Costs

```json
{
 "binance": {
  "fee_bp_per_side": 4.5,
  "fee_alt_bp": 5.0,
  "spread_bp_median_collected": 0.05936574830176158,
  "exec_delay_rt_bp": 0.42
 },
 "cfd": {
  "symbol": "ETHUSD",
  "symbol_id": 10029,
  "price_path": "binance_proxy",
  "spread_rt_bp": 17.6,
  "commission_rt_bp": 0.0,
  "slip_rt_bp": 1.03,
  "exec_delay_rt_bp": 0.42
 }
}
```

