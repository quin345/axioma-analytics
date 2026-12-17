# PRE-REGISTRATION v5: v4 with a data-driven Newey-West bandwidth

Option 1 from FINDINGS_v4_GATE_FAILED.md. Written and committed before any v5 statistic is computed. Everything
except the standard-error lag rule is identical to v4 (`PREREGISTRATION_v4.md`): the same two predictors
(`vix_chg1`, `ret_24h`), the same two targets (`fwd_ret_24h`, `fwd_absret_24h`), the same decision sample (every
24th hourly decision row), the same standardised OLS, the same Bonferroni threshold (0.05 / 4 = 0.0125), the same
two-half sign-stability rule, and the same gate of 200 random-walk paths with a 5% limit per test.

## The one change: lag rule

Newey-West (1994) automatic lag selection for the Bartlett kernel: maxlags = floor(4 * (T / 100) ** (2 / 9)), where
T is the number of sampled points in the sample being tested. At T of about 687 this gives 6 lags (v4 used 2).
This rule is fixed in advance; it is not tuned to any result.

## Gate and real run

Unchanged from v4: the gate runs first on 200 random-walk paths; if any test's rejection rate at p < 0.0125 exceeds 5%,
the real run is not executed and the result is recorded as a finding. If the gate passes, the real run follows once.

## Out of scope

Anything not listed above; no other features, targets, horizons or estimators are tried in this round.
