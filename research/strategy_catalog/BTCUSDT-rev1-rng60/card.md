# BTCUSDT-rev1-rng60

**Deploy status: DEPLOYABLE** (forward test / discretionary). Research verdict: no edge after costs - test net -0.33 bp/trade on cfd (1304 trades), 90% lower bound -1.00, validation net -1.16; test net <= 0 after costs

Run `BTCUSDT-20261122T184007Z` (2026-11-22T18:40:07Z), pre-registration sf1m-v1.1 sha256 `83e3f7e2e91b` (lock ok: True), commit `22fe127`.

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
| 1 | C01 | reversal_1m | direction | 15 | +0.0963 (+67.84) | 0.000 | +0.0986 (+26.50, 0.000) | +0.0962 (+30.97) |
| 2 | C04 | range_reversal_60m | confirm | 5 | +0.2264 (+60.20) | 0.000 | +0.2244 (+30.03, 0.000) | +0.2252 (+28.62) |
| 3 | C05 | poc_reversion_60m | journal | 5 | +0.1556 (+43.79) | 0.000 | +0.1556 (+19.32, 0.000) | +0.1610 (+20.14) |

## Strategy

hold 15 bars, entry_z 2.5 (chosen on discovery), z over 60 bars, stop 4.0 x sigma_bar, size x0.5 when z_size > 2.0, filter z > 2.0, primary path cfd.

## Backtest (size-weighted bp per trade; test = the verdict window)

| Path | Segment | Trades | Gross | Net | Net 90% lower | Hit | Sharpe/day (ann) | Max DD | Trades/day | Stops |
|---|---|---|---|---|---|---|---|---|---|---|
| binance | discovery | 6714 | +0.82 | -8.61 | -8.96 | 0.27 | -36.52 | 57859 | 28.8 | 0.50 |
| binance | validation | 1716 | +0.27 | -9.17 | -9.74 | 0.20 | -42.98 | 15728 | 28.6 | 0.54 |
| binance | test | 1304 | +1.10 | -8.33 | -9.01 | 0.24 | -34.09 | 11150 | 26.6 | 0.52 |
| binance | test_fee_5bp | 1304 | +1.10 | -9.33 | -10.01 | 0.23 | -37.13 | 12442 | 26.6 | 0.52 |
| cfd | discovery | 6714 | +0.82 | -0.61 | -0.95 | 0.40 | -2.80 | 4238 | 28.8 | 0.50 |
| cfd | validation | 1716 | +0.27 | -1.16 | -1.73 | 0.37 | -6.38 | 2085 | 28.6 | 0.54 |
| cfd | test | 1304 | +1.10 | -0.33 | -1.00 | 0.38 | -1.56 | 1230 | 26.6 | 0.52 |

## All 20 hypotheses (discovery best cell; validation at that cell)

| Key | Name | Family | Tier | Status | Valid days d/v/t | h | Disc pIC (t, HAC t) | q | Val pIC (t, p) | Pass d / v |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | reversal_1m | direction | archive | scored | 233/60/49 | 15 | +0.0963 (+67.84, +2.54) | 0.000 | +0.0986 (+26.50, 0.000) | y / y |
| C02 | momentum_15m | direction | archive | scored | 233/60/49 | 1 | -0.0489 (-32.46, +0.08) | 1.000 | -0.0573 (-21.93, 1.000) | n / n |
| C03 | momentum_60m | direction | archive | scored | 233/60/49 | 1 | -0.0944 (-57.58, -1.07) | 1.000 | -0.1066 (-35.83, 1.000) | n / n |
| C04 | range_reversal_60m | direction | archive | scored | 233/60/49 | 5 | +0.2264 (+60.20, +1.04) | 0.000 | +0.2244 (+30.03, 0.000) | y / y |
| C05 | poc_reversion_60m | direction | archive | scored | 233/60/49 | 5 | +0.1556 (+43.79, +1.77) | 0.000 | +0.1556 (+19.32, 0.000) | y / y |
| C06 | taker_flow_1m | direction | archive | scored | 233/60/49 | 1 | -0.0053 (-2.22, +0.98) | 1.000 | +0.0315 (+4.34, 0.000) | n / n |
| C07 | taker_flow_15m | direction | archive | scored | 233/60/49 | 1 | -0.0492 (-24.49, -0.36) | 1.000 | -0.0445 (-12.06, 1.000) | n / n |
| C08 | unabsorbed_flow_15m | direction | archive | scored | 233/60/49 | 1 | -0.0002 (-0.09, -0.87) | 1.000 | +0.0064 (+1.36, 0.089) | n / n |
| C09 | premium_reversion | direction | archive | scored | 232/60/49 | 1 | +0.0131 (+5.60, +0.70) | 0.000 | +0.0080 (+1.91, 0.030) | y / y |
| C10 | index_lead_1m | direction | archive | scored | 232/60/49 | 1 | +0.0087 (+3.45, +6.75) | 0.002 | -0.0177 (-3.57, 1.000) | y / n |
| C11 | depth_imbalance_1pct | direction | archive_depth | scored | 233/60/47 | 5 | +0.1974 (+43.06, +2.79) | 0.000 | +0.1602 (+8.23, 0.000) | y / y |
| C12 | activity_predicts_vol | volatility | archive | scored | 233/60/49 | 1 | +0.0520 (+27.05, +36.63) | 0.000 | +0.0723 (+21.52, 0.000) | y / y |
| C13 | vol_regime_shift | volatility | archive | scored | 233/60/49 | 5 | -0.4000 (-91.69, -30.13) | 1.000 | -0.3724 (-52.52, 1.000) | n / n |
| C14 | oi_shock_vol | volatility | archive_metrics | scored | 233/60/49 | 1 | +0.0717 (+26.85, -2.83) | 0.000 | +0.0574 (+11.08, 0.000) | n / n |
| C15 | thin_book_vol | volatility | archive_depth | scored | 233/60/47 | 1 | +0.0326 (+17.57, +2.81) | 0.000 | +0.0440 (+8.57, 0.000) | y / y |
| L01 | l5_imbalance | direction | collector | insufficient_sample | 1 (late tier; eligible 2027-01-30) | - | - (-, -) | - | - (-, -) | n / n |
| L02 | microprice_deviation | direction | collector | insufficient_sample | 1 (late tier; eligible 2027-01-30) | - | - (-, -) | - | - (-, -) | n / n |
| L03 | spread_predicts_vol | spread | collector | insufficient_sample | 0 (late tier; eligible 2027-02-01) | - | - (-, -) | - | - (-, -) | n / n |
| X01 | cfd_basis_reversion | direction | cfd_depth | insufficient_sample | 1 (late tier; eligible 2027-01-29) | - | - (-, -) | - | - (-, -) | n / n |
| X02 | cfd_lead_1m | direction | cfd_depth | insufficient_sample | 1 (late tier; eligible 2027-01-29) | - | - (-, -) | - | - (-, -) | n / n |
| B00 | vol_clustering | volatility | archive | scored | 233/60/49 | 1 | -0.0098 (-4.50, +103.86) | - | +0.0159 (+3.56, 0.000) | n / n |

## Deployability

* bot gap (information, not a gate): journal C05 poc_reversion_60m: journal only, logged as null in the bot's journal (needs traded volume per 1m bar; the bot's bars carry quote-update counts of 10 s mids)
* live today: direction C01 reversal_1m: computed live from the bot's 1-minute bars
* live today: confirm C04 range_reversal_60m: computed live from the bot's 1-minute bars
* live today: hold 15 bars, z-window 60 bars, Parkinson stop: bot keys hold_bars, zwindow_bars, stop_sigma
* live today: signal feed: Binance BTCUSDT as a [signal] source (deploy form: Binance source)
* live today: input: the bot's 1-minute bars are built from 10 s mid buckets, the research used trade klines (docs/STRATEGY_ARTIFACTS.md, Input differences: range_reversal_60m differs most)

## Costs

```json
{
 "binance": {
  "fee_bp_per_side": 4.5,
  "fee_alt_bp": 5.0,
  "spread_bp_median_collected": 0.016637434680664004,
  "exec_delay_rt_bp": 0.42
 },
 "cfd": {
  "symbol": "BTCUSD",
  "symbol_id": 10026,
  "price_path": "binance_proxy",
  "spread_rt_bp": 0.84,
  "commission_rt_bp": 0.0,
  "slip_rt_bp": 0.17,
  "exec_delay_rt_bp": 0.42
 }
}
```

