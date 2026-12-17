# PRE-REGISTRATION v4: two fixed predictors of XAUUSD, Newey-West OLS, no search

Option 2 from FINDINGS_v3_GATE_FAILED.md. Written and committed before any v4 statistic is computed. No selection
step: the features and targets below are the whole study. Do not edit after the first run.

## Design

- Predictors (2, fixed):
  - `vix_chg1`: change of the VIX close over the last FRED observation, known from the day after its date (as v1/v2).
  - `ret_24h`: log return of XAUUSD over the last 24 hourly closes, known at the close of that hour.
- Targets (2, fixed): `fwd_ret_24h` (log return over the next 24 hourly closes) and `fwd_absret_24h` (its absolute value).
  4 tests in total.
- Decision sample: every 24th hourly decision row (same as v2/v3), so the 24-hour target windows do not overlap.
- Model, per test: OLS of target on the predictor, standardised to mean 0 and sd 1 over the whole sample (so the
  coefficient is the change in target per 1 sd of the predictor). Standard errors: Newey-West (HAC), 2 lags.
- Significance: two-sided p < 0.05 / 4 = 0.0125 (Bonferroni over the 4 tests).
- Stability: the same coefficient must keep its sign in each of the two halves of the sample (split at the median
  sample time, no embargo needed for two halves). A test is "supported" only if both conditions hold. Nothing else is
  reported as a finding; all 4 coefficients and p-values are reported.

## Null check (required before the real run)

On 200 random-walk price paths (same construction as v2: one coherent path, real timestamps and volatility; the
macro series are real, as in the real run), each of the 4 tests is run with the same OLS. Gate: the rejection rate of
each test at p < 0.0125 must be at most 5% (expected about 1.25%). If any test exceeds 5%, the real run is not
executed and the result is recorded as a finding.

## Power (stated before running)

About 687 sampled points, so a coefficient's standard error is roughly 0.04 standardised units. The design can detect a
standardised effect of about 0.1 (about 2.5 standard errors). Smaller effects are not detectable.

## Out of scope

Trading costs, execution, other features, other targets, other horizons.
