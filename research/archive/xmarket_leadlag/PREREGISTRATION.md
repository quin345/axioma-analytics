# PRE-REGISTRATION: cross-market hourly lead-lag into XAUUSD

Written and committed before any statistic from the new hourly data was computed. It must not be edited after the first
run; a change is a new study with a recorded reason.

## Why this design

The daily gold study is limited by gold history: the broker starts in February 2024, and FRED withdrew its gold price series
(`GOLDAMGBD228NLBM`, `GOLDPMGBD228NLBM` and `GOLDBLLBMUSD` return 404, checked 2026-12-02). Hourly data gives about 16,000
hours of gold in the same 2.8 years, instead of about 700 days. The new Fabric data (`bars.ctrader_ohlcv`, 13 acgmarkets
symbols, all periods) makes an hourly cross-market test possible. Previous studies (daily macro; weekly blocks) are not
reused.

## Question

Does the most recent completed hour of another market predict XAUUSD's next hour or next four hours?

## Data

- Bars: `bars.ctrader_ohlcv`, period H1, broker acgmarkets, account 49208255. Store symbols: XAUUSD (target) and
  XAGUSD, USOIL, UKOIL, US500, US30, NAS100, EURUSD, USDJPY, GBPUSD, AUDUSD, USDCAD, USDCHF (predictors).
- Each bar is known at its close (open + 1 h). The hourly grid is the set of bar close times; a missing bar is NaN.
- Returns: log(close_t / close_{t-1}) on the grid, per symbol.

## Predictors (13, fixed; positive = predicts a higher gold return)

1. `r_<SYM>_1h` for each of the 12 other symbols: that symbol's return in the last completed hour (its bar closing at t).
2. `r_XAU_1h`: gold's own return in the last completed hour (a control: momentum or reversal inside the hour).

## Targets (2, fixed)

- `fwd_1h`: gold log return over the next hour (close t to close t+1h).
- `fwd_4h`: gold log return over the next four hours (close t to close t+4h; overlapping, handled by HAC).

Tests: 13 predictors x 2 targets = 26.

## Sample and split

- Decision rows: every grid hour where the gold bar and the predictor's bar both exist and the targets exist.
- Chronological split at the 60% quantile of decision time (train), with the holdout starting 24 hours after the cut
  (embargo). Holdout is the rest.

## Model and statistic

Per test: OLS of target on the predictor, both standardised over the train (or holdout) sample. Standard errors:
Newey-West (HAC) with maxlags = floor(4 * (T / 100) ** (2 / 9)), T = number of rows in the sample.

## Selection (train only)

Benjamini-Hochberg over the 26 train p-values at q = 0.10. Selected tests must also have the predicted sign (the sign of
the train coefficient).

## Confirmation (holdout, once)

A selected test is confirmed if its holdout coefficient has the same sign as its train coefficient AND its holdout p-value
is below 0.05 / k, where k is the number of selected tests (Bonferroni). If k = 0, nothing is confirmed.

## Null check (required before the real run)

Null model: the target is permuted across calendar days. Each UTC day's target series is moved as a block to another day
(a random permutation of days, seed 7000 + i, 100 paths). Within-day structure of the target is kept; the link between
predictor and target is destroyed, including same-hour links.

Gate: on the 100 null paths, the train-selection procedure (BH at 0.10 over 26 tests) must select at least one test on at
most 15% of paths. If the gate fails, the real run is not executed and the result is recorded as a finding.

## Power (stated before running)

About 16,000 hourly rows (train about 9,600). The standard error of a standardised coefficient at the 1-hour horizon is about
0.01, so an effect of about 0.03 is detectable on the train sample. On the holdout (about 6,000 rows) the threshold is about
0.04 at the Bonferroni level. Smaller effects are not detectable.

## Out of scope

Trading costs and execution (this tests predictability only); other targets and horizons; other predictors; any change to
the protocol after the first run.
