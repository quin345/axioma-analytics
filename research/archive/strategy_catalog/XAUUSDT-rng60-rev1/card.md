# XAUUSDT-rng60-rev1

**Deploy status: DEPLOYABLE** (forward test / discretionary). Research verdict: no edge after costs - test net -1.16 bp/trade on cfd (3161 trades), 90% lower bound -1.43, validation net -1.03; test net <= 0 after costs

Run `XAUUSDT-20261122T184007Z` (2026-11-22T18:40:07Z), pre-registration sf1m-v1.1 sha256 `83e3f7e2e91b` (lock ok: True), commit `22fe127`.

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
| 1 | C04 | range_reversal_60m | direction | 15 | +0.3325 (+49.80) | 0.000 | +0.3158 (+32.68, 0.000) | +0.3149 (+27.29) |
| 2 | C01 | reversal_1m | confirm | 15 | +0.1060 (+33.48) | 0.000 | +0.0845 (+23.24, 0.000) | +0.0809 (+19.95) |
| 3 | C11 | depth_imbalance_1pct | journal | 1 | +0.0550 (+17.81) | 0.000 | +0.0749 (+11.32, 0.000) | +0.0770 (+11.42) |

## Strategy

hold 15 bars, entry_z 1.0 (chosen on discovery), z over 60 bars, stop 4.0 x sigma_bar, size x0.5 when z_size > 2.0, filter z > 2.0, primary path cfd.

## Backtest (size-weighted bp per trade; test = the verdict window)

| Path | Segment | Trades | Gross | Net | Net 90% lower | Hit | Sharpe/day (ann) | Max DD | Trades/day | Stops |
|---|---|---|---|---|---|---|---|---|---|---|
| binance | discovery | 23026 | +0.88 | -8.57 | -8.77 | 0.20 | -44.32 | 198903 | 98.8 | 0.58 |
| binance | validation | 6317 | +0.32 | -9.13 | -9.29 | 0.15 | -94.50 | 57691 | 105.3 | 0.63 |
| binance | test | 5109 | +0.32 | -9.13 | -9.30 | 0.15 | -106.45 | 46682 | 104.3 | 0.63 |
| binance | test_fee_5bp | 5109 | +0.32 | -10.13 | -10.30 | 0.13 | -109.21 | 51790 | 104.3 | 0.63 |
| cfd | discovery | 14231 | +0.98 | -0.73 | -0.92 | 0.42 | -5.44 | 10564 | 71.9 | 0.53 |
| cfd | validation | 3859 | +0.66 | -1.03 | -1.27 | 0.41 | -11.45 | 4006 | 74.2 | 0.56 |
| cfd | test | 3161 | +0.55 | -1.16 | -1.43 | 0.41 | -13.58 | 3814 | 75.3 | 0.56 |

## All 20 hypotheses (discovery best cell; validation at that cell)

| Key | Name | Family | Tier | Status | Valid days d/v/t | h | Disc pIC (t, HAC t) | q | Val pIC (t, p) | Pass d / v |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | reversal_1m | direction | archive | scored | 233/60/49 | 15 | +0.1060 (+33.48, +5.61) | 0.000 | +0.0845 (+23.24, 0.000) | y / y |
| C02 | momentum_15m | direction | archive | scored | 233/60/49 | 1 | -0.0625 (-29.24, -0.95) | 1.000 | -0.0511 (-17.37, 1.000) | n / n |
| C03 | momentum_60m | direction | archive | scored | 233/60/49 | 1 | -0.1108 (-53.22, -0.95) | 1.000 | -0.1023 (-28.63, 1.000) | n / n |
| C04 | range_reversal_60m | direction | archive | scored | 233/60/49 | 15 | +0.3325 (+49.80, +2.31) | 0.000 | +0.3158 (+32.68, 0.000) | y / y |
| C05 | poc_reversion_60m | direction | archive | scored | 233/60/49 | 15 | +0.2379 (+38.40, +2.76) | 0.000 | +0.2352 (+21.74, 0.000) | y / y |
| C06 | taker_flow_1m | direction | archive | scored | 231/60/49 | 1 | +0.0272 (+5.53, -5.34) | 0.000 | +0.0539 (+6.90, 0.000) | n / n |
| C07 | taker_flow_15m | direction | archive | scored | 233/60/49 | 1 | -0.0174 (-5.53, -6.03) | 1.000 | +0.0012 (+0.20, 0.421) | n / n |
| C08 | unabsorbed_flow_15m | direction | archive | scored | 232/60/49 | 1 | +0.0271 (+10.54, +1.17) | 0.000 | +0.0329 (+5.83, 0.000) | y / y |
| C09 | premium_reversion | direction | archive | scored | 232/60/49 | 5 | +0.0643 (+7.29, +5.11) | 0.000 | +0.0485 (+3.42, 0.001) | y / y |
| C10 | index_lead_1m | direction | archive | scored | 232/60/49 | 15 | +0.0261 (+4.89, +12.90) | 0.000 | -0.0164 (-2.83, 0.997) | y / n |
| C11 | depth_imbalance_1pct | direction | archive_depth | scored | 232/60/47 | 1 | +0.0550 (+17.81, +0.36) | 0.000 | +0.0749 (+11.32, 0.000) | y / y |
| C12 | activity_predicts_vol | volatility | archive | scored | 230/60/49 | 1 | +0.0337 (+14.60, +27.19) | 0.000 | +0.0449 (+13.14, 0.000) | y / y |
| C13 | vol_regime_shift | volatility | archive | scored | 230/60/49 | 1 | -0.3158 (-42.42, -17.86) | 1.000 | -0.2955 (-20.87, 1.000) | n / n |
| C14 | oi_shock_vol | volatility | archive_metrics | scored | 230/60/49 | 5 | +0.0725 (+8.84, -0.63) | 0.000 | +0.0832 (+6.74, 0.000) | n / n |
| C15 | thin_book_vol | volatility | archive_depth | scored | 229/60/47 | 1 | +0.0336 (+11.22, +2.71) | 0.000 | +0.0240 (+5.77, 0.000) | y / y |
| L01 | l5_imbalance | direction | collector | insufficient_sample | 1 (late tier; eligible 2027-01-30) | - | - (-, -) | - | - (-, -) | n / n |
| L02 | microprice_deviation | direction | collector | insufficient_sample | 1 (late tier; eligible 2027-01-30) | - | - (-, -) | - | - (-, -) | n / n |
| L03 | spread_predicts_vol | spread | collector | insufficient_sample | 0 (late tier; eligible 2027-02-01) | - | - (-, -) | - | - (-, -) | n / n |
| X01 | cfd_basis_reversion | direction | cfd_tick | scored | 164/43/35 | 1 | +0.0731 (+9.39, +20.64) | 0.000 | +0.0468 (+5.87, 0.000) | y / y |
| X02 | cfd_lead_1m | direction | cfd_tick | scored | 164/43/35 | 1 | +0.0818 (+13.15, +16.54) | 0.000 | +0.0583 (+8.63, 0.000) | y / y |
| B00 | vol_clustering | volatility | archive | scored | 233/60/49 | 1 | -0.0040 (-1.79, +87.31) | - | -0.0037 (-0.78, 0.780) | n / n |

## Deployability

* bot gap (information, not a gate): journal C11 depth_imbalance_1pct: journal only, logged as null in the bot's journal (needs the +-1 % bookDepth notional; the bot reads top of book only)
* live today: direction C04 range_reversal_60m: computed live from the bot's 1-minute bars
* live today: confirm C01 reversal_1m: computed live from the bot's 1-minute bars
* live today: hold 15 bars, z-window 60 bars, Parkinson stop: bot keys hold_bars, zwindow_bars, stop_sigma
* live today: signal feed: Binance XAUUSDT as a [signal] source (deploy form: Binance source)
* live today: input: the bot's 1-minute bars are built from 10 s mid buckets, the research used trade klines (docs/STRATEGY_ARTIFACTS.md, Input differences: range_reversal_60m differs most)

## Costs

```json
{
 "binance": {
  "fee_bp_per_side": 4.5,
  "fee_alt_bp": 5.0,
  "spread_bp_median_collected": 0.028203911565643898,
  "exec_delay_rt_bp": 0.42
 },
 "cfd": {
  "symbol": "XAUUSD",
  "symbol_id": 41,
  "price_path": "cfd_tick",
  "spread_rt_bp": null,
  "commission_rt_bp": 0.89,
  "slip_rt_bp": 0.17,
  "exec_delay_rt_bp": 0.42
 }
}
```

