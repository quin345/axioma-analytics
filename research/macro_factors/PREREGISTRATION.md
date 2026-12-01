# PRE-REGISTRATION: macro and multi-timeframe predictors of XAUUSD

Written and committed before any XAUUSD return, feature value, IC or test statistic was computed. It must not be
edited after the first real run; a change after that is a new study with a new name and a recorded reason.
Before this file, only row counts, date coverage and the latest price and yield levels (Fabric `bars.ctrader_ohlcv`,
`market.us_treasury_10y`, `market.vix_index`) were looked at. No return, feature value, IC or test statistic was.

## Question

Does any of these, known at a decision time t, predict the XAUUSD forward return or forward absolute return
over the next 1, 4 or 24 hours?
- macro: FRED 10-year Treasury yield (DGS10) and VIX close (VIXCLS), daily;
- XAUUSD, multi-timeframe: H1 bars (returns, realised volatility, range) and D1 bars (momentum), from our own
  cTrader collector (acgmarkets 49208255, `XAUUSD.pro`, store symbol `XAUUSD`), plus the M1 return of the
  last hour as a short-horizon reversal feature.

## Data

- Fabric `bars.ctrader_ohlcv`: H1 16,482 bars (2024-02-19 16:00 to 2026-12-01 21:00 UTC), D1 723 bars (2024-02-18
  to 2026-11-30), M1 982,234 bars (2024-02-19 16:48 to 2026-12-01 21:54). Gaps are kept as gaps (no fill).
- Fabric `market.us_treasury_10y` (16,212 daily rows) and `market.vix_index` (9,328 daily rows), from FRED
  (1962-01-02 and 1990-01-02 onwards). Only the overlap with the bars is used (about 2.8 years).
- Targets are log returns of the H1 close price (the broker's `close`).

## Availability rule (no look-ahead)

- A bar is known at its close time (open + period).
- A FRED observation dated d is known from d + 1 day 00:00 UTC (FRED publishes after the US close; one day is the
  conservative lag). At decision time t, the macro value is the latest observation with date <= (date(t) - 1 day).
- Decision times: every H1 bar close in the sample. Features at t use only bars that closed at or before t.

## Features (each is one candidate predictor; positive = predicts a higher target)

Macro (daily, as above):
1. `y10_level`: DGS10 level, percent.
2. `y10_chg5`: change of DGS10 over the last 5 observations (percentage points).
3. `vix_level`: VIX close.
4. `vix_chg1`: change of the VIX close over the last observation.
5. `vix_chg5`: change of the VIX close over the last 5 observations.
6. `vix_z252`: VIX level minus its trailing 252-observation mean, divided by its trailing std.

XAUUSD, H1 and D1 (price-based):
7. `ret_1h`: log return of the last closed H1 bar.
8. `ret_4h`: log return over the last 4 H1 bars.
9. `ret_24h`: log return over the last 24 H1 bars.
10. `ret_120h`: log return over the last 120 H1 bars (about 5 trading days).
11. `rv_24h`: standard deviation of H1 log returns over the last 24 bars.
12. `rv_120h`: standard deviation of H1 log returns over the last 120 bars.
13. `range_24h`: (high - low) over the last 24 H1 bars divided by the close.
14. `d1_mom5`: log return over the last 5 completed D1 bars (a D1 bar counts as completed when it closed by t).
15. `d1_mom20`: log return over the last 20 completed D1 bars.
16. `m1_ret_60`: log return over the last 60 M1 bars (the last hour, M1 resolution).
17. `macro_x_ret`: `ret_24h` times the sign of `vix_chg1` (interaction: gold move in a day with a rising VIX).

## Targets (horizons from t, in H1 bars: 1, 4, 24)

- `fwd_ret_1h`, `fwd_ret_4h`, `fwd_ret_24h`: forward log return of the H1 close.
- `fwd_absret_24h`: absolute forward 24-hour return (a volatility target; sign predicted positive for vol features).
- Targets are overlapping. Overlap is handled in the statistics, not by dropping data.

## Protocol

1. Chronological split at 60% of the decision times (train) and 40% (holdout). Embargo: 24 H1 bars (the longest
   horizon) between them, so no target in train overlaps a holdout feature.
2. Statistic: Spearman rank IC of feature vs target on each calendar week (blocks). Mean IC across blocks and its
   t-statistic over blocks (the block is the unit, so overlap inside a week does not inflate t).
3. Selection (train only): for each feature x target (17 x 4 = 68 tests), the block t-statistic. Benjamini-Hochberg
   FDR at q = 0.10 over all 68 tests.
4. Confirmation (holdout, once): a selected feature is confirmed if its holdout mean IC has the same sign as its
   train IC AND its holdout block t-statistic exceeds 1.96 at Bonferroni level 0.05 / (number of selected tests).
5. Robustness: placebo, every selected feature shifted by 30 calendar days (breaks the timing link); its IC must
   be indistinguishable from zero on the holdout.
6. Reporting: every test (train IC, t, q, holdout IC, t), not only the selected ones.

## Power (stated before running)

About 687 days of H1 data give ~98 weekly blocks (~40 in the holdout). The block-IC standard deviation for
hourly return targets is expected near 0.1, so the standard error of a mean IC over the holdout is about 0.016: an
IC of about 0.04 to 0.05 is the smallest effect this design can confirm at the Bonferroni level. Smaller effects
cannot be ruled out. The short sample is the main limitation; daily-target results rest on about 700 daily points.

## Out of scope

Trading costs, position sizing and execution (this is a predictability study only). No cross-asset data
beyond the two FRED series. No parameter search beyond the 17 features listed.
