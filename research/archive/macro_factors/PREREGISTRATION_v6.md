# PRE-REGISTRATION v6: two predictors of the signed 24-hour XAUUSD return, Newey-West (automatic lags)

Follows FINDINGS_v5_GATE_FAILED.md. Written and committed before any v6 statistic is computed and before any v6 gate
or real-data run. Do not edit after the first run.

## Why this version

In v4 and v5 the only test that failed the random-path gate was the absolute-return target for VIX change
(`vix_chg1 ~ fwd_absret_24h`, 5.5% against a 5% limit, with and without the automatic lag rule). The three tests
with signed or price-based outcomes passed the gate in both versions. v6 drops the absolute-return target and keeps
the other tests as they were. The target is dropped on the basis of the gate failure, not the real data: no real-data
result has been computed for v4, v5 or v6. This is a narrowing of the design after a failed gate, and it is recorded
as such; it is not a new search.

## Design

- Predictors (2, fixed): `vix_chg1` (daily VIX change, known from the day after its FRED date) and `ret_24h` (XAUUSD
  log return over the last 24 hourly closes).
- Target (1, fixed): `fwd_ret_24h`, the log return over the next 24 hourly closes.
- Decision sample: every 24th hourly decision row (non-overlapping targets), as in v2 to v5.
- Model per test: OLS of target on the predictor, standardised over the sample (coefficient = change in target per
  1 sd of the predictor).
- Standard errors: Newey-West (HAC) with maxlags = floor(4 * (T / 100) ** (2 / 9)), T = sampled points (v5 rule).
- Significance: two-sided p < 0.05 / 2 = 0.025 (Bonferroni over the 2 tests).
- Stability: the coefficient must have the same sign in each half of the sample (split at the median sample time).
- Supported: significant AND stable sign. All coefficients, standard errors and p-values are reported.

## Gate (before the real run)

On the same 200 random-walk paths as v4 and v5 (seed 20260101, same construction), each of the 2 tests must have a
rejection rate at p < 0.025 of at most 5%. If either exceeds 5%, the real run is not executed and the result is
recorded as a finding.

## Power

About 687 sampled points: standard error of a standardised coefficient about 0.04, so an effect of about 0.1 (2.5
standard errors) is detectable. Smaller effects are not.

## Out of scope

Other targets (including the absolute return), other predictors, other horizons, other estimators, trading costs.
